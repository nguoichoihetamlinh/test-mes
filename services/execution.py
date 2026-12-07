"""M3 Theo dõi WIP, truy xuất và M4 Thu thập dữ liệu công đoạn."""
import pandas as pd

from db.database import fetch_one, query_df, transaction
from services import planning as P
from services.common import now_str, to_dt


def stations_in_order(ma_san_pham):
    return list(query_df("SELECT ma_tram FROM quy_trinh WHERE ma_san_pham = ? ORDER BY thu_tu",
                         (ma_san_pham,))["ma_tram"])


def next_station(ma_lsx):
    """Trạm kế tiếp lệnh phải đi qua (None nếu đã qua hết)."""
    lsx = fetch_one("SELECT ma_san_pham FROM lenh_san_xuat WHERE ma_lsx = ?", (ma_lsx,))
    if not lsx:
        raise ValueError(f"Không tìm thấy lệnh sản xuất {ma_lsx}")
    done = set(query_df("SELECT ma_tram FROM nhat_ky_cong_doan WHERE ma_lsx = ? AND thoi_diem_ket_thuc IS NOT NULL",
                        (ma_lsx,))["ma_tram"])
    for s in stations_in_order(lsx["ma_san_pham"]):
        if s not in done:
            return s
    return None


def input_quantity(ma_lsx, ma_tram):
    """Số lượng vào trạm = số đạt của trạm trước; trạm đầu = số lượng kế hoạch."""
    lsx = fetch_one("SELECT ma_san_pham, so_luong_ke_hoach FROM lenh_san_xuat WHERE ma_lsx = ?", (ma_lsx,))
    route = stations_in_order(lsx["ma_san_pham"])
    i = route.index(ma_tram)
    if i == 0:
        return lsx["so_luong_ke_hoach"]
    prev = fetch_one("SELECT so_luong_dat FROM nhat_ky_cong_doan WHERE ma_lsx = ? AND ma_tram = ?"
                     " AND thoi_diem_ket_thuc IS NOT NULL", (ma_lsx, route[i - 1]))
    return prev["so_luong_dat"] if prev else 0


def _set_order_status(ma_lsx, new_status, ts, conn):
    """Cập nhật trạng thái lệnh và ghi lịch sử (dùng P.change_status nếu M2 đã cài đặt)."""
    try:
        P.change_status(ma_lsx, new_status, ts=ts, conn=conn)
    except NotImplementedError:
        row = conn.execute("SELECT trang_thai FROM lenh_san_xuat WHERE ma_lsx = ?", (ma_lsx,)).fetchone()
        if not row:
            raise ValueError(f"Không tìm thấy lệnh sản xuất {ma_lsx}")
        cur = row["trang_thai"]
        if not P.can_transition(cur, new_status):
            raise ValueError(f"Không thể chuyển trạng thái lệnh từ '{cur}' sang '{new_status}'")
        conn.execute("UPDATE lenh_san_xuat SET trang_thai = ? WHERE ma_lsx = ?", (new_status, ma_lsx))
        conn.execute(
            "INSERT INTO lich_su_trang_thai (ma_lsx, tu_trang_thai, den_trang_thai, thoi_diem) VALUES (?, ?, ?, ?)",
            (ma_lsx, cur, new_status, ts),
        )


def issue_material(ma_lsx, ts, conn):
    """Xuất vật tư theo BOM, lấy lô nhập trước xuất trước (FIFO). Trả về mã lô nguyên liệu chính."""
    existing = conn.execute(
        """SELECT gd.ma_lo FROM giao_dich_kho gd
           JOIN lo_vat_tu lv ON lv.ma_lo = gd.ma_lo
           JOIN vat_tu vt ON vt.ma_vat_tu = lv.ma_vat_tu
           WHERE gd.ma_lsx = ? AND gd.loai = 'xuất'
           ORDER BY CASE WHEN LOWER(vt.loai) LIKE '%nguyên liệu%' THEN 0 ELSE 1 END, gd.id ASC
           LIMIT 1""",
        (ma_lsx,),
    ).fetchone()
    if existing:
        return existing["ma_lo"]

    lsx = conn.execute(
        "SELECT ma_san_pham, so_luong_ke_hoach FROM lenh_san_xuat WHERE ma_lsx = ?",
        (ma_lsx,),
    ).fetchone()
    if not lsx:
        raise ValueError(f"Không tìm thấy lệnh sản xuất {ma_lsx}")

    bom_rows = conn.execute(
        """SELECT b.ma_vat_tu, b.dinh_muc, COALESCE(b.ty_le_hao_hut_pct, 0) AS hao_hut,
                  v.ten_vat_tu, v.loai
           FROM bom b
           JOIN vat_tu v ON v.ma_vat_tu = b.ma_vat_tu
           WHERE b.ma_san_pham = ?
           ORDER BY b.ma_vat_tu""",
        (lsx["ma_san_pham"],),
    ).fetchall()

    first_lot = None
    primary_raw_lot = None

    for item in bom_rows:
        needed = round(item["dinh_muc"] * (1.0 + item["hao_hut"] / 100.0) * lsx["so_luong_ke_hoach"], 4)
        remaining = needed
        lots = conn.execute(
            """SELECT ma_lo, so_luong_con FROM lo_vat_tu
               WHERE ma_vat_tu = ? AND so_luong_con > 0
               ORDER BY ngay_nhap ASC, ma_lo ASC""",
            (item["ma_vat_tu"],),
        ).fetchall()

        for lot in lots:
            if remaining <= 1e-6:
                break
            take = round(min(float(lot["so_luong_con"]), remaining), 4)
            conn.execute(
                "UPDATE lo_vat_tu SET so_luong_con = ROUND(so_luong_con - ?, 4) WHERE ma_lo = ?",
                (take, lot["ma_lo"]),
            )
            conn.execute(
                "INSERT INTO giao_dich_kho (ma_lo, loai, so_luong, ma_lsx, thoi_diem) VALUES (?, 'xuất', ?, ?, ?)",
                (lot["ma_lo"], take, ma_lsx, ts),
            )
            if first_lot is None:
                first_lot = lot["ma_lo"]
            if primary_raw_lot is None and "nguyên liệu" in (item["loai"] or "").lower():
                primary_raw_lot = lot["ma_lo"]
            remaining = round(remaining - take, 4)

        if remaining > 1e-6:
            raise ValueError(
                f"Không đủ tồn kho vật tư {item['ma_vat_tu']} ({item['ten_vat_tu']}) để xuất cho lệnh {ma_lsx}"
            )

    return primary_raw_lot or first_lot


def start_operation(ma_lsx, ma_tram, ts=None, ma_nv=None):
    """Công nhân báo bắt đầu công đoạn. Kiểm tra trạng thái lệnh và thứ tự trạm."""
    ts = ts or now_str()
    lsx = fetch_one("SELECT * FROM lenh_san_xuat WHERE ma_lsx = ?", (ma_lsx,))
    if not lsx:
        raise ValueError(f"Không tìm thấy lệnh sản xuất {ma_lsx}")
    if lsx["trang_thai"] not in (P.DA_PHAT_LENH, P.DANG_SX):
        raise ValueError(f"Lệnh {ma_lsx} đang ở trạng thái '{lsx['trang_thai']}', không thể bắt đầu công đoạn")

    expected = next_station(ma_lsx)
    if expected is None:
        raise ValueError(f"Lệnh {ma_lsx} đã hoàn thành tất cả các công đoạn")
    if ma_tram != expected:
        raise ValueError(f"Sai thứ tự công đoạn: trạm kế tiếp của lệnh {ma_lsx} là {expected}, không phải {ma_tram}")

    running = fetch_one(
        "SELECT id FROM nhat_ky_cong_doan WHERE ma_lsx = ? AND ma_tram = ? AND thoi_diem_ket_thuc IS NULL",
        (ma_lsx, ma_tram),
    )
    if running:
        raise ValueError(f"Công đoạn tại trạm {ma_tram} của lệnh {ma_lsx} đang chạy (ID #{running['id']}), chưa kết thúc")

    if ma_nv is None:
        pc = fetch_one("SELECT ma_nv FROM phan_cong WHERE ma_lsx = ? AND ma_tram = ?", (ma_lsx, ma_tram))
        ma_nv = pc["ma_nv"] if pc else None

    if ma_nv is not None:
        skill = fetch_one("SELECT 1 FROM ky_nang WHERE ma_nv = ? AND ma_tram = ?", (ma_nv, ma_tram))
        if not skill:
            raise ValueError(f"Công nhân {ma_nv} không có kỹ năng thực hiện tại trạm {ma_tram}")

    qty_in = input_quantity(ma_lsx, ma_tram)
    if qty_in <= 0:
        raise ValueError(f"Số lượng đầu vào tại trạm {ma_tram} bằng 0, không thể triển khai công đoạn")

    with transaction() as conn:
        ma_lo = issue_material(ma_lsx, ts, conn)
        if lsx["trang_thai"] == P.DA_PHAT_LENH:
            _set_order_status(ma_lsx, P.DANG_SX, ts, conn)
        cur = conn.execute(
            """INSERT INTO nhat_ky_cong_doan (ma_lsx, ma_tram, ma_nv, ma_lo_vat_tu, thoi_diem_bat_dau)
               VALUES (?, ?, ?, ?, ?)""",
            (ma_lsx, ma_tram, ma_nv, ma_lo, ts),
        )
        return cur.lastrowid


def finish_operation(log_id, so_dat, so_loi, ts=None):
    """Báo kết thúc công đoạn; trạm cuối thì cập nhật kết quả lệnh và chuyển Hoàn thành."""
    ts = ts or now_str()
    if so_dat < 0 or so_loi < 0:
        raise ValueError("Số lượng đạt và số lượng lỗi không được nhỏ hơn 0")

    log = fetch_one("SELECT * FROM nhat_ky_cong_doan WHERE id = ?", (log_id,))
    if not log:
        raise ValueError(f"Không tìm thấy nhật ký công đoạn #{log_id}")
    if log["thoi_diem_ket_thuc"] is not None:
        raise ValueError(f"Công đoạn #{log_id} đã được kết thúc trước đó")
    if to_dt(ts) < to_dt(log["thoi_diem_bat_dau"]):
        raise ValueError("Thời điểm kết thúc không được sớm hơn thời điểm bắt đầu")

    qty_in = input_quantity(log["ma_lsx"], log["ma_tram"])
    if int(so_dat) + int(so_loi) != int(qty_in):
        raise ValueError(f"Tổng đạt ({so_dat}) + lỗi ({so_loi}) phải bằng số lượng đầu vào trạm ({qty_in})")

    with transaction() as conn:
        conn.execute(
            """UPDATE nhat_ky_cong_doan
               SET thoi_diem_ket_thuc = ?, so_luong_dat = ?, so_luong_loi = ?
               WHERE id = ?""",
            (ts, int(so_dat), int(so_loi), log_id),
        )
        lsx = conn.execute("SELECT * FROM lenh_san_xuat WHERE ma_lsx = ?", (log["ma_lsx"],)).fetchone()
        route = [
            r["ma_tram"]
            for r in conn.execute(
                "SELECT ma_tram FROM quy_trinh WHERE ma_san_pham = ? ORDER BY thu_tu",
                (lsx["ma_san_pham"],),
            ).fetchall()
        ]
        tot_loi = conn.execute(
            "SELECT COALESCE(SUM(so_luong_loi), 0) AS s FROM nhat_ky_cong_doan WHERE ma_lsx = ?",
            (log["ma_lsx"],),
        ).fetchone()["s"]

        if log["ma_tram"] == route[-1]:
            conn.execute(
                "UPDATE lenh_san_xuat SET so_luong_dat = ?, so_luong_loi = ? WHERE ma_lsx = ?",
                (int(so_dat), int(tot_loi), log["ma_lsx"]),
            )
            _set_order_status(log["ma_lsx"], P.HOAN_THANH, ts, conn)
        else:
            conn.execute(
                "UPDATE lenh_san_xuat SET so_luong_loi = ? WHERE ma_lsx = ?",
                (int(tot_loi), log["ma_lsx"]),
            )


def wip_status():
    """Bảng WIP: lệnh đang sản xuất, trạm hiện tại, số trạm đã qua."""
    cols = [
        "ma_lsx", "ma_dh", "ma_san_pham", "ten_san_pham", "trang_thai",
        "so_luong_ke_hoach", "so_luong_wip", "tram_hien_tai",
        "tinh_trang_tram", "so_tram_da_qua", "tong_so_tram",
    ]
    orders = query_df(
        """SELECT l.ma_lsx, l.ma_dh, l.ma_san_pham, s.ten_san_pham, l.trang_thai, l.so_luong_ke_hoach
           FROM lenh_san_xuat l
           JOIN san_pham s ON s.ma_san_pham = l.ma_san_pham
           WHERE l.trang_thai IN (?, ?, ?)
           ORDER BY COALESCE(l.uu_tien, 999), l.ma_lsx""",
        (P.DANG_SX, P.DA_PHAT_LENH, P.TAM_DUNG),
    )
    if orders.empty:
        return pd.DataFrame(columns=cols)

    records = []
    for _, r in orders.iterrows():
        ma_lsx = r["ma_lsx"]
        route = stations_in_order(r["ma_san_pham"])
        logs = query_df(
            "SELECT ma_tram, thoi_diem_ket_thuc FROM nhat_ky_cong_doan WHERE ma_lsx = ? ORDER BY id",
            (ma_lsx,),
        )
        done_count = int(logs["thoi_diem_ket_thuc"].notna().sum()) if not logs.empty else 0
        running = logs[logs["thoi_diem_ket_thuc"].isna()] if not logs.empty else pd.DataFrame()

        if not running.empty:
            cur_tram = running.iloc[-1]["ma_tram"]
            tinh_trang = "Đang gia công"
            qty_wip = input_quantity(ma_lsx, cur_tram)
        else:
            nxt = next_station(ma_lsx)
            cur_tram = nxt if nxt else "Hoàn tất"
            tinh_trang = "Chờ vào trạm" if nxt else "Đã xong"
            qty_wip = input_quantity(ma_lsx, nxt) if nxt else 0

        records.append({
            "ma_lsx": ma_lsx,
            "ma_dh": r["ma_dh"],
            "ma_san_pham": r["ma_san_pham"],
            "ten_san_pham": r["ten_san_pham"],
            "trang_thai": r["trang_thai"],
            "so_luong_ke_hoach": int(r["so_luong_ke_hoach"]),
            "so_luong_wip": int(qty_wip),
            "tram_hien_tai": cur_tram,
            "tinh_trang_tram": tinh_trang,
            "so_tram_da_qua": done_count,
            "tong_so_tram": len(route),
        })
    return pd.DataFrame(records, columns=cols)


def trace_order(ma_lsx):
    """Hồ sơ phả hệ của một lệnh: công đoạn, lô vật tư, kiểm tra, dừng máy."""
    lsx = fetch_one(
        """SELECT l.*, s.ten_san_pham, d.ma_kh, k.ten_kh
           FROM lenh_san_xuat l
           JOIN san_pham s ON s.ma_san_pham = l.ma_san_pham
           JOIN don_hang d ON d.ma_dh = l.ma_dh
           JOIN khach_hang k ON k.ma_kh = d.ma_kh
           WHERE l.ma_lsx = ?""",
        (ma_lsx,),
    )
    if not lsx:
        raise ValueError(f"Không tìm thấy lệnh sản xuất {ma_lsx}")

    cong_doan = query_df(
        """SELECT nk.id, nk.ma_tram, t.ten_tram, nk.ma_nv, nv.ho_ten,
                  nk.ma_lo_vat_tu, nk.thoi_diem_bat_dau, nk.thoi_diem_ket_thuc,
                  nk.so_luong_dat, nk.so_luong_loi
           FROM nhat_ky_cong_doan nk
           JOIN tram t ON t.ma_tram = nk.ma_tram
           LEFT JOIN nhan_vien nv ON nv.ma_nv = nk.ma_nv
           WHERE nk.ma_lsx = ?
           ORDER BY nk.id""",
        (ma_lsx,),
    )
    vat_tu = query_df(
        """SELECT gd.id, gd.ma_lo, lv.ma_vat_tu, vt.ten_vat_tu, lv.ma_ncc,
                  ncc.ten_ncc, lv.so_chung_chi, gd.so_luong, gd.thoi_diem
           FROM giao_dich_kho gd
           JOIN lo_vat_tu lv ON lv.ma_lo = gd.ma_lo
           JOIN vat_tu vt ON vt.ma_vat_tu = lv.ma_vat_tu
           LEFT JOIN nha_cung_cap ncc ON ncc.ma_ncc = lv.ma_ncc
           WHERE gd.ma_lsx = ? AND gd.loai = 'xuất'
           ORDER BY gd.id""",
        (ma_lsx,),
    )
    kiem_tra = query_df(
        """SELECT kt.id, kt.ma_tram, t.ten_tram, kt.thoi_diem, kt.so_mau,
                  kt.so_dat, kt.ma_loi, ml.ten_loi, kt.so_luong_loi, kt.ket_luan, kt.ma_nv_qc
           FROM kiem_tra_chat_luong kt
           JOIN tram t ON t.ma_tram = kt.ma_tram
           LEFT JOIN ma_loi ml ON ml.ma_loi = kt.ma_loi
           WHERE kt.ma_lsx = ?
           ORDER BY kt.id""",
        (ma_lsx,),
    )
    dung_may = query_df(
        """SELECT dm.id, dm.ma_tb, tb.ten_tb, tb.ma_tram, dm.thoi_diem_bat_dau,
                  dm.thoi_diem_ket_thuc, dm.ma_nguyen_nhan, nn.ten AS ten_nguyen_nhan, dm.ghi_chu
           FROM dung_may dm
           JOIN thiet_bi tb ON tb.ma_tb = dm.ma_tb
           LEFT JOIN nguyen_nhan_dung nn ON nn.ma_nguyen_nhan = dm.ma_nguyen_nhan
           WHERE dm.ma_lsx = ?
           ORDER BY dm.id""",
        (ma_lsx,),
    )
    return {
        "lenh": lsx,
        "cong_doan": cong_doan,
        "vat_tu": vat_tu,
        "kiem_tra": kiem_tra,
        "dung_may": dung_may,
    }


def trace_lot(ma_lo):
    """Truy xuất ngược: lô vật tư đã dùng cho những lệnh, đơn hàng, khách hàng nào."""
    lot = fetch_one(
        """SELECT lv.*, vt.ten_vat_tu, vt.don_vi, ncc.ten_ncc
           FROM lo_vat_tu lv
           JOIN vat_tu vt ON vt.ma_vat_tu = lv.ma_vat_tu
           LEFT JOIN nha_cung_cap ncc ON ncc.ma_ncc = lv.ma_ncc
           WHERE lv.ma_lo = ?""",
        (ma_lo,),
    )
    if not lot:
        raise ValueError(f"Không tìm thấy lô vật tư {ma_lo}")

    usage = query_df(
        """SELECT gd.ma_lo, lv.ma_vat_tu, vt.ten_vat_tu, gd.so_luong AS so_luong_xuat,
                  gd.thoi_diem AS thoi_diem_xuat, gd.ma_lsx, l.trang_thai AS trang_thai_lsx,
                  l.ma_san_pham, sp.ten_san_pham, l.so_luong_ke_hoach, l.so_luong_dat,
                  d.ma_dh, d.ngay_giao, k.ma_kh, k.ten_kh
           FROM giao_dich_kho gd
           JOIN lo_vat_tu lv ON lv.ma_lo = gd.ma_lo
           JOIN vat_tu vt ON vt.ma_vat_tu = lv.ma_vat_tu
           JOIN lenh_san_xuat l ON l.ma_lsx = gd.ma_lsx
           JOIN san_pham sp ON sp.ma_san_pham = l.ma_san_pham
           JOIN don_hang d ON d.ma_dh = l.ma_dh
           JOIN khach_hang k ON k.ma_kh = d.ma_kh
           WHERE gd.ma_lo = ? AND gd.loai = 'xuất'
           ORDER BY gd.thoi_diem, gd.ma_lsx""",
        (ma_lo,),
    )
    return {"lo": lot, "su_dung": usage}
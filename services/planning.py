"""M2 Lệnh sản xuất và điều độ."""
import pandas as pd

from db.database import fetch_one, query_df, transaction
from services.common import (due_in_work_minutes, now_str, to_dt, to_str,
                             work_minutes_to_dt)
from services.master_data import get_stock

# ---------- Vòng đời trạng thái lệnh ----------
MOI_TAO, DA_LAP_LICH, DA_PHAT_LENH = "Mới tạo", "Đã lập lịch", "Đã phát lệnh"
DANG_SX, TAM_DUNG, HOAN_THANH, DA_DONG, DA_HUY = (
    "Đang sản xuất", "Tạm dừng", "Hoàn thành", "Đã đóng", "Đã hủy")

TRANSITIONS = {
    MOI_TAO: {DA_LAP_LICH, DA_HUY},
    DA_LAP_LICH: {DA_PHAT_LENH, DA_HUY, DA_LAP_LICH},   # được lập lịch lại
    DA_PHAT_LENH: {DANG_SX},
    DANG_SX: {TAM_DUNG, HOAN_THANH},
    TAM_DUNG: {DANG_SX},
    HOAN_THANH: {DA_DONG},
    DA_DONG: set(),
    DA_HUY: set(),
}
RULES = {"FIFO": "Đến trước làm trước (ngày đặt)",
         "EDD": "Hạn giao sớm nhất trước",
         "SPT": "Thời gian gia công ngắn nhất trước"}


def can_transition(cur, new):
    return new in TRANSITIONS.get(cur, set())


def _apply_status(conn, ma_lsx, new, ts):
    row = conn.execute(
        "SELECT trang_thai FROM lenh_san_xuat WHERE ma_lsx = ?", (ma_lsx,)
    ).fetchone()
    if row is None:
        raise ValueError(f"Không tìm thấy lệnh sản xuất {ma_lsx}")
    cur = row["trang_thai"]
    if not can_transition(cur, new):
        raise ValueError(f"Không thể chuyển trạng thái lệnh {ma_lsx} từ '{cur}' sang '{new}'")
    conn.execute(
        "UPDATE lenh_san_xuat SET trang_thai = ? WHERE ma_lsx = ?", (new, ma_lsx)
    )
    conn.execute(
        """INSERT INTO lich_su_trang_thai(ma_lsx, tu_trang_thai, den_trang_thai, thoi_diem)
           VALUES (?, ?, ?, ?)""",
        (ma_lsx, cur, new, ts),
    )


def change_status(ma_lsx, new, ts=None, conn=None):
    """Đổi trạng thái lệnh, chặn chuyển trạng thái không hợp lệ, ghi lịch sử."""
    ts = ts or now_str()
    if conn is not None:
        _apply_status(conn, ma_lsx, new, ts)
    else:
        with transaction() as c:
            _apply_status(c, ma_lsx, new, ts)


def new_order_code(day, conn):
    """Sinh mã LSX-yyMMdd-xx kế tiếp cho ngày day."""
    prefix = f"LSX-{to_dt(day):%y%m%d}-"
    n = conn.execute(
        "SELECT COUNT(*) FROM lenh_san_xuat WHERE ma_lsx LIKE ?", (prefix + "%",)
    ).fetchone()[0]
    return f"{prefix}{n + 1:02d}"


def create_work_order(ma_dh, ts=None):
    """Tạo lệnh sản xuất từ một đơn hàng 'mới'. Trả về mã lệnh."""
    ts = ts or now_str()
    with transaction() as conn:
        dh = conn.execute(
            "SELECT * FROM don_hang WHERE ma_dh = ?", (ma_dh,)
        ).fetchone()
        if dh is None:
            raise ValueError(f"Không tìm thấy đơn hàng {ma_dh}")
        if str(dh["trang_thai"]).strip().lower() != "mới":
            raise ValueError(
                f"Đơn hàng {ma_dh} có trạng thái '{dh['trang_thai']}', chỉ lập lệnh cho đơn 'mới'"
            )

        ma_lsx = new_order_code(ts, conn)
        conn.execute(
            """INSERT INTO lenh_san_xuat(
                   ma_lsx, ma_dh, ma_san_pham, so_luong_ke_hoach,
                   so_luong_dat, so_luong_loi, trang_thai, ngay_tao
               ) VALUES (?, ?, ?, ?, 0, 0, ?, ?)""",
            (ma_lsx, ma_dh, dh["ma_san_pham"], dh["so_luong"], MOI_TAO, ts),
        )
        conn.execute(
            """INSERT INTO lich_su_trang_thai(ma_lsx, tu_trang_thai, den_trang_thai, thoi_diem)
               VALUES (?, NULL, ?, ?)""",
            (ma_lsx, MOI_TAO, ts),
        )
        conn.execute(
            "UPDATE don_hang SET trang_thai = 'đã lập lệnh' WHERE ma_dh = ?", (ma_dh,)
        )
    return ma_lsx


def get_routing(ma_san_pham):
    return query_df("SELECT * FROM quy_trinh WHERE ma_san_pham = ? ORDER BY thu_tu", (ma_san_pham,))


def material_requirements(ma_lsx):
    """Nhu cầu vật tư của lệnh = định mức x (1 + hao hụt) x số lượng; so với tồn kho."""
    lsx = fetch_one("SELECT * FROM lenh_san_xuat WHERE ma_lsx = ?", (ma_lsx,))
    if lsx is None:
        raise ValueError(f"Không tìm thấy lệnh sản xuất {ma_lsx}")

    qty = float(lsx["so_luong_ke_hoach"])
    bom = query_df(
        """SELECT b.ma_vat_tu, v.ten_vat_tu, b.don_vi, b.dinh_muc, b.ty_le_hao_hut_pct
           FROM bom b
           JOIN vat_tu v ON v.ma_vat_tu = b.ma_vat_tu
           WHERE b.ma_san_pham = ?
           ORDER BY b.ma_vat_tu""",
        (lsx["ma_san_pham"],),
    )
    if bom.empty:
        return pd.DataFrame(
            columns=["ma_vat_tu", "ten_vat_tu", "don_vi", "can", "ton_hien_tai", "thieu", "du_vat_tu"]
        )

    stock = get_stock()[["ma_vat_tu", "ton_hien_tai"]]
    df = bom.merge(stock, on="ma_vat_tu", how="left")
    df["ton_hien_tai"] = df["ton_hien_tai"].fillna(0.0)
    df["can"] = df["dinh_muc"] * (1.0 + df["ty_le_hao_hut_pct"].fillna(0.0) / 100.0) * qty
    df["thieu"] = (df["can"] - df["ton_hien_tai"]).clip(lower=0.0)
    df["du_vat_tu"] = df["ton_hien_tai"] >= (df["can"] - 1e-6)
    return df[["ma_vat_tu", "ten_vat_tu", "don_vi", "can", "ton_hien_tai", "thieu", "du_vat_tu"]]


def schedule_orders(rule, start_day, orders=None):
    """Lập lịch flow shop 5 trạm, chuyển cả lô giữa các trạm.

    rule: FIFO | EDD | SPT. orders: DataFrame lệnh cần xếp (mặc định: lệnh Mới tạo/Đã lập lịch).
    Trả về (plan, summary): plan = mỗi lệnh x mỗi trạm có bat_dau/ket_thuc;
    summary = mỗi lệnh có thời điểm hoàn thành, hạn giao, số phút trễ.
    """
    if rule not in RULES:
        raise ValueError(f"Quy tắc điều độ không hợp lệ: {rule}")

    if orders is None:
        orders_df = query_df(
            """SELECT l.*, d.ngay_dat, d.ngay_giao
               FROM lenh_san_xuat l
               JOIN don_hang d ON d.ma_dh = l.ma_dh
               WHERE l.trang_thai IN (?, ?)""",
            (MOI_TAO, DA_LAP_LICH),
        )
    else:
        orders_df = orders.copy()
        if "ngay_dat" not in orders_df.columns or "ngay_giao" not in orders_df.columns:
            dh_df = query_df("SELECT ma_dh, ngay_dat, ngay_giao FROM don_hang")
            orders_df = orders_df.merge(dh_df, on="ma_dh", how="left")

    plan_cols = [
        "ma_lsx", "ma_dh", "ma_san_pham", "uu_tien", "thu_tu", "ma_tram",
        "ten_cong_doan", "start_min", "end_min", "bat_dau", "ket_thuc",
    ]
    sum_cols = [
        "ma_lsx", "ma_dh", "ma_san_pham", "uu_tien", "hoan_thanh_phut",
        "ket_thuc", "ngay_giao", "han_giao_phut", "tre_phut", "bi_tre",
    ]
    if orders_df.empty:
        return pd.DataFrame(columns=plan_cols), pd.DataFrame(columns=sum_cols)

    # Tính tổng thời gian gia công của từng lệnh để phục vụ quy tắc SPT
    routings = {}
    total_proc = []
    for r in orders_df.itertuples():
        rt = get_routing(r.ma_san_pham)
        routings[r.ma_lsx] = rt
        p_time = (
            rt["thoi_gian_chuan_bi_phut"].fillna(0.0)
            + pd.to_numeric(rt["thoi_gian_chuan_phut"].astype(str).str.replace(",", "."), errors="coerce").fillna(0.0) * float(r.so_luong_ke_hoach)
        ).sum()
        total_proc.append(p_time)
    orders_df["tong_thoi_gian"] = total_proc

    if rule == "FIFO":
        orders_df = orders_df.sort_values(["ngay_dat", "ma_lsx"], ascending=[True, True])
    elif rule == "EDD":
        orders_df = orders_df.sort_values(["ngay_giao", "ngay_dat", "ma_lsx"], ascending=[True, True, True])
    elif rule == "SPT":
        orders_df = orders_df.sort_values(["tong_thoi_gian", "ngay_giao", "ma_lsx"], ascending=[True, True, True])

    station_free = {}
    plan_rows = []
    summary_rows = []

    for idx, r in enumerate(orders_df.itertuples(), start=1):
        rt = routings[r.ma_lsx]
        prev_end = 0.0
        for op in rt.itertuples():
            dur = float(str(op.thoi_gian_chuan_bi_phut or 0.0).replace(",", ".")) + float(str(op.thoi_gian_chuan_phut or 0.0).replace(",", ".")) * float(r.so_luong_ke_hoach)
            st_min = max(prev_end, station_free.get(op.ma_tram, 0.0))
            en_min = st_min + dur
            station_free[op.ma_tram] = en_min
            prev_end = en_min

            plan_rows.append({
                "ma_lsx": r.ma_lsx,
                "ma_dh": r.ma_dh,
                "ma_san_pham": r.ma_san_pham,
                "uu_tien": idx,
                "thu_tu": int(op.thu_tu),
                "ma_tram": op.ma_tram,
                "ten_cong_doan": op.ten_cong_doan,
                "start_min": st_min,
                "end_min": en_min,
                "bat_dau": to_str(work_minutes_to_dt(start_day, st_min)),
                "ket_thuc": to_str(work_minutes_to_dt(start_day, en_min)),
            })

        due_min = float(due_in_work_minutes(start_day, r.ngay_giao))
        late_min = max(0.0, prev_end - due_min)
        summary_rows.append({
            "ma_lsx": r.ma_lsx,
            "ma_dh": r.ma_dh,
            "ma_san_pham": r.ma_san_pham,
            "uu_tien": idx,
            "hoan_thanh_phut": prev_end,
            "ket_thuc": to_str(work_minutes_to_dt(start_day, prev_end)),
            "ngay_giao": r.ngay_giao,
            "han_giao_phut": due_min,
            "tre_phut": late_min,
            "bi_tre": late_min > 0,
        })

    return pd.DataFrame(plan_rows, columns=plan_cols), pd.DataFrame(summary_rows, columns=sum_cols)


def compare_rules(start_day):
    """So sánh 3 quy tắc: makespan, tổng phút trễ, số lệnh trễ."""
    rows = []
    for rule in RULES:
        plan, summary = schedule_orders(rule, start_day)
        makespan = float(plan["end_min"].max()) if not plan.empty else 0.0
        tong_tre = float(summary["tre_phut"].sum()) if not summary.empty else 0.0
        so_tre = int(summary["bi_tre"].sum()) if not summary.empty else 0
        rows.append({
            "quy_tac": rule,
            "mo_ta": RULES[rule],
            "makespan_phut": makespan,
            "tong_tre_phut": tong_tre,
            "so_lenh_tre": so_tre,
        })
    return pd.DataFrame(rows)


def save_schedule(plan):
    """Ghi thứ tự ưu tiên và thời gian kế hoạch vào lệnh, chuyển sang Đã lập lịch."""
    if plan is None or plan.empty:
        return
    ts = now_str()
    with transaction() as conn:
        for ma_lsx, g in plan.groupby("ma_lsx", sort=False):
            uu_tien = int(g["uu_tien"].iloc[0])
            bat_dau_kh = g.sort_values("start_min")["bat_dau"].iloc[0]
            ket_thuc_kh = g.sort_values("end_min")["ket_thuc"].iloc[-1]
            _apply_status(conn, ma_lsx, DA_LAP_LICH, ts)
            conn.execute(
                """UPDATE lenh_san_xuat
                   SET uu_tien = ?, bat_dau_kh = ?, ket_thuc_kh = ?
                   WHERE ma_lsx = ?""",
                (uu_tien, bat_dau_kh, ket_thuc_kh, ma_lsx),
            )


def eligible_workers(ma_tram, ma_ca=None):
    sql = """SELECT n.ma_nv, n.ho_ten, n.ma_ca, k.muc_thanh_thao FROM nhan_vien n
             JOIN ky_nang k ON k.ma_nv = n.ma_nv WHERE k.ma_tram = ? AND n.vai_tro = 'công nhân'"""
    params = [ma_tram]
    if ma_ca:
        sql += " AND n.ma_ca = ?"
        params.append(ma_ca)
    return query_df(sql + " ORDER BY k.muc_thanh_thao DESC, n.ma_nv", tuple(params))


def assign_worker(ma_lsx, ma_tram, ma_nv, ma_ca, ngay):
    """Phân công công nhân cho một công đoạn; chặn người không có kỹ năng ở trạm đó."""
    lsx = fetch_one("SELECT ma_lsx FROM lenh_san_xuat WHERE ma_lsx = ?", (ma_lsx,))
    if lsx is None:
        raise ValueError(f"Không tìm thấy lệnh sản xuất {ma_lsx}")

    nv = fetch_one("SELECT * FROM nhan_vien WHERE ma_nv = ?", (ma_nv,))
    if nv is None:
        raise ValueError(f"Không tìm thấy nhân viên {ma_nv}")
    if nv["vai_tro"] != "công nhân":
        raise ValueError(f"Nhân viên {ma_nv} ({nv['vai_tro']}) không phải công nhân sản xuất")

    skill = fetch_one(
        "SELECT * FROM ky_nang WHERE ma_nv = ? AND ma_tram = ?", (ma_nv, ma_tram)
    )
    if skill is None:
        raise ValueError(f"Công nhân {ma_nv} chưa có kỹ năng tại trạm {ma_tram}")

    ngay_str = str(ngay)[:10]
    with transaction() as conn:
        conn.execute(
            """INSERT OR REPLACE INTO phan_cong(ma_lsx, ma_tram, ma_nv, ma_ca, ngay)
               VALUES (?, ?, ?, ?, ?)""",
            (ma_lsx, ma_tram, ma_nv, ma_ca, ngay_str),
        )


def auto_assign(ma_lsx, ma_ca, ngay):
    """Gán cho mỗi trạm công nhân thành thạo nhất trong ca."""
    lsx = fetch_one("SELECT * FROM lenh_san_xuat WHERE ma_lsx = ?", (ma_lsx,))
    if lsx is None:
        raise ValueError(f"Không tìm thấy lệnh sản xuất {ma_lsx}")

    rt = get_routing(lsx["ma_san_pham"])
    if rt.empty:
        raise ValueError(f"Sản phẩm {lsx['ma_san_pham']} chưa có quy trình sản xuất")

    assigned = []
    for r in rt.itertuples():
        workers = eligible_workers(r.ma_tram, ma_ca)
        if workers.empty:
            raise ValueError(f"Không có công nhân có kỹ năng cho trạm {r.ma_tram} trong {ma_ca}")
        best_nv = workers.iloc[0]["ma_nv"]
        assign_worker(ma_lsx, r.ma_tram, best_nv, ma_ca, ngay)
        assigned.append({"ma_tram": r.ma_tram, "ma_nv": best_nv, "ma_ca": ma_ca})
    return pd.DataFrame(assigned)


def release_order(ma_lsx, ts=None):
    """Phát lệnh xuống trạm: đủ vật tư và đủ phân công 5 trạm mới được phát."""
    ts = ts or now_str()
    lsx = fetch_one("SELECT * FROM lenh_san_xuat WHERE ma_lsx = ?", (ma_lsx,))
    if lsx is None:
        raise ValueError(f"Không tìm thấy lệnh sản xuất {ma_lsx}")

    if not can_transition(lsx["trang_thai"], DA_PHAT_LENH):
        raise ValueError(
            f"Lệnh {ma_lsx} đang ở trạng thái '{lsx['trang_thai']}', cần ở '{DA_LAP_LICH}' trước khi phát lệnh"
        )

    req = material_requirements(ma_lsx)
    thieu_vt = req[~req["du_vat_tu"]]
    if not thieu_vt.empty:
        ds = ", ".join(thieu_vt["ma_vat_tu"].tolist())
        raise ValueError(f"Không đủ vật tư để phát lệnh {ma_lsx} (thiếu: {ds})")

    rt = get_routing(lsx["ma_san_pham"])
    pc = query_df("SELECT DISTINCT ma_tram FROM phan_cong WHERE ma_lsx = ?", (ma_lsx,))
    required_stations = set(rt["ma_tram"].tolist())
    assigned_stations = set(pc["ma_tram"].tolist())
    missing_stations = sorted(required_stations - assigned_stations)
    if missing_stations or len(assigned_stations) < 5:
        raise ValueError(
            f"Lệnh {ma_lsx} chưa phân công đủ 5 trạm (còn thiếu: {', '.join(missing_stations)})"
        )

    change_status(ma_lsx, DA_PHAT_LENH, ts=ts)
"""M2 Lệnh sản xuất và điều độ."""
import pandas as pd

from db.database import fetch_one, query_df, transaction
from services.common import (due_in_work_minutes, now_str, to_dt, to_str,
                             work_minutes_to_dt)

# ---------- Vòng đời trạng thái lệnh (Bước 3, mục 4.1) ----------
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


def change_status(ma_lsx, new, ts=None, conn=None):
    """Đổi trạng thái lệnh, chặn chuyển trạng thái không hợp lệ, ghi lịch sử."""
    ts = ts or now_str()

    def _apply(c):
        row = c.execute("SELECT trang_thai FROM lenh_san_xuat WHERE ma_lsx = ?", (ma_lsx,)).fetchone()
        if not row:
            raise ValueError(f"Không tìm thấy lệnh sản xuất {ma_lsx}")
        cur = row["trang_thai"]
        if not can_transition(cur, new):
            raise ValueError(f"Không thể chuyển trạng thái lệnh từ '{cur}' sang '{new}'")
        c.execute("UPDATE lenh_san_xuat SET trang_thai = ? WHERE ma_lsx = ?", (new, ma_lsx))
        c.execute(
            "INSERT INTO lich_su_trang_thai (ma_lsx, tu_trang_thai, den_trang_thai, thoi_diem) VALUES (?, ?, ?, ?)",
            (ma_lsx, cur, new, ts),
        )
        return new

    if conn is not None:
        return _apply(conn)
    with transaction() as c:
        return _apply(c)


def new_order_code(day, conn):
    """Sinh mã LSX-yyMMdd-xx kế tiếp cho ngày day."""
    prefix = f"LSX-{to_dt(day):%y%m%d}-"
    n = conn.execute("SELECT COUNT(*) FROM lenh_san_xuat WHERE ma_lsx LIKE ?", (prefix + "%",)).fetchone()[0]
    return f"{prefix}{n + 1:02d}"


def create_work_order(ma_dh, ts=None):
    """Tạo lệnh sản xuất từ một đơn hàng 'mới'. Trả về mã lệnh."""
    ts = ts or now_str()
    dh = fetch_one("SELECT * FROM don_hang WHERE ma_dh = ?", (ma_dh,))
    if not dh:
        raise ValueError(f"Không tìm thấy đơn hàng {ma_dh}")
    if (dh["trang_thai"] or "").strip().lower() != "mới":
        raise ValueError(f"Đơn hàng {ma_dh} đang ở trạng thái '{dh['trang_thai']}', chỉ tạo lệnh từ đơn 'mới'")

    with transaction() as conn:
        ma_lsx = new_order_code(ts, conn)
        conn.execute(
            """INSERT INTO lenh_san_xuat
               (ma_lsx, ma_dh, ma_san_pham, so_luong_ke_hoach, so_luong_dat, so_luong_loi, trang_thai, ngay_tao)
               VALUES (?, ?, ?, ?, 0, 0, ?, ?)""",
            (ma_lsx, ma_dh, dh["ma_san_pham"], int(dh["so_luong"]), MOI_TAO, ts),
        )
        conn.execute("UPDATE don_hang SET trang_thai = 'đã lập lệnh' WHERE ma_dh = ?", (ma_dh,))
        conn.execute(
            "INSERT INTO lich_su_trang_thai (ma_lsx, tu_trang_thai, den_trang_thai, thoi_diem) VALUES (?, NULL, ?, ?)",
            (ma_lsx, MOI_TAO, ts),
        )
        return ma_lsx


def get_routing(ma_san_pham):
    return query_df("SELECT * FROM quy_trinh WHERE ma_san_pham = ? ORDER BY thu_tu", (ma_san_pham,))


def material_requirements(ma_lsx):
    """Nhu cầu vật tư của lệnh = định mức x (1 + hao hụt) x số lượng; so với tồn kho."""
    lsx = fetch_one("SELECT * FROM lenh_san_xuat WHERE ma_lsx = ?", (ma_lsx,))
    if not lsx:
        raise ValueError(f"Không tìm thấy lệnh sản xuất {ma_lsx}")

    df = query_df(
        """SELECT b.ma_vat_tu, v.ten_vat_tu, v.don_vi, b.dinh_muc,
                  COALESCE(b.ty_le_hao_hut_pct, 0) AS ty_le_hao_hut_pct,
                  COALESCE((SELECT SUM(lv.so_luong_con) FROM lo_vat_tu lv WHERE lv.ma_vat_tu = b.ma_vat_tu), 0) AS ton_kho
           FROM bom b
           JOIN vat_tu v ON v.ma_vat_tu = b.ma_vat_tu
           WHERE b.ma_san_pham = ?
           ORDER BY b.ma_vat_tu""",
        (lsx["ma_san_pham"],),
    )
    if df.empty:
        return pd.DataFrame(
            columns=["ma_vat_tu", "ten_vat_tu", "don_vi", "dinh_muc", "ty_le_hao_hut_pct", "nhu_cau", "ton_kho", "thieu", "du_vat_tu"]
        )

    qty = float(lsx["so_luong_ke_hoach"])
    df["can"] = df["nhu_cau"] = (df["dinh_muc"] * (1.0 + df["ty_le_hao_hut_pct"] / 100.0) * qty).round(4)
    df["thieu"] = (df["nhu_cau"] - df["ton_kho"]).clip(lower=0.0).round(4)
    df["du_vat_tu"] = df["ton_kho"] >= (df["nhu_cau"] - 1e-6)
    return df


def _proc_minutes(row, qty):
    """Tính tổng thời gian gia công (phút) của một công đoạn cho số lượng qty."""
    cols = set(row.index)
    setup = 0.0
    for c in ("thoi_gian_chuan_bi_phut", "chuan_bi_phut", "thoi_gian_chuan_bi", "tg_chuan_bi"):
        if c in cols and pd.notna(row[c]):
            setup = float(row[c])
            break

    unit = 0.0
    if "thoi_gian_don_vi_phut" in cols and pd.notna(row["thoi_gian_don_vi_phut"]):
        unit = float(row["thoi_gian_don_vi_phut"]) * qty
    elif "thoi_gian_chu_ky_giay" in cols and pd.notna(row["thoi_gian_chu_ky_giay"]):
        unit = (float(row["thoi_gian_chu_ky_giay"]) / 60.0) * qty
    elif "thoi_gian_phut" in cols and pd.notna(row["thoi_gian_phut"]):
        unit = float(row["thoi_gian_phut"]) * qty
    else:
        for c in cols:
            if "giay" in c and pd.notna(row[c]):
                unit = (float(row[c]) / 60.0) * qty
                break
            if "phut" in c and "chuan_bi" not in c and pd.notna(row[c]):
                unit = float(row[c]) * qty
                break
    return round(setup + unit, 2)


def schedule_orders(rule, start_day, orders=None):
    """Lập lịch flow shop 5 trạm, chuyển cả lô giữa các trạm.

    rule: FIFO | EDD | SPT. orders: DataFrame lệnh cần xếp (mặc định: lệnh Mới tạo/Đã lập lịch).
    Trả về (plan, summary): plan = mỗi lệnh x mỗi trạm có bat_dau/ket_thuc;
    summary = mỗi lệnh có thời điểm hoàn thành, hạn giao, số phút trễ.
    """
    rule = (rule or "").upper()
    if rule not in RULES:
        raise ValueError(f"Quy tắc điều độ không hợp lệ: {rule}")

    if orders is None:
        orders = query_df(
            """SELECT l.ma_lsx, l.ma_dh, l.ma_san_pham, s.ten_san_pham,
                      l.so_luong_ke_hoach, l.trang_thai, d.ngay_dat, d.ngay_giao
               FROM lenh_san_xuat l
               JOIN don_hang d ON d.ma_dh = l.ma_dh
               JOIN san_pham s ON s.ma_san_pham = l.ma_san_pham
               WHERE l.trang_thai IN (?, ?)
               ORDER BY l.ma_lsx""",
            (MOI_TAO, DA_LAP_LICH),
        )
    else:
        orders = orders.copy()
        if not orders.empty and ("ngay_dat" not in orders.columns or "ngay_giao" not in orders.columns):
            dh_info = query_df("SELECT ma_dh, ngay_dat, ngay_giao FROM don_hang")
            orders = orders.merge(dh_info, on="ma_dh", how="left")

    plan_cols = ["uu_tien", "ma_lsx", "ma_dh", "ma_san_pham", "ma_tram", "thu_tu", "start_min", "end_min", "bat_dau_phut", "ket_thuc_phut", "bat_dau", "ket_thuc"]
    sum_cols = ["uu_tien", "ma_lsx", "ma_dh", "ma_san_pham", "so_luong_ke_hoach", "bat_dau", "hoan_thanh", "ket_thuc", "han_giao", "hoan_thanh_phut", "tre_phut", "tre"]
    if orders.empty:
        return pd.DataFrame(columns=plan_cols), pd.DataFrame(columns=sum_cols)

    routings = {}
    tot_mins = []
    for _, r in orders.iterrows():
        sp = r["ma_san_pham"]
        if sp not in routings:
            routings[sp] = get_routing(sp)
        rt = routings[sp]
        tot_mins.append(sum(_proc_minutes(st_row, float(r["so_luong_ke_hoach"])) for _, st_row in rt.iterrows()))
    orders["tong_phut"] = tot_mins

    if rule == "FIFO":
        orders = orders.sort_values(["ngay_dat", "ma_lsx"], kind="mergesort")
    elif rule == "EDD":
        orders = orders.sort_values(["ngay_giao", "ma_lsx"], kind="mergesort")
    elif rule == "SPT":
        orders = orders.sort_values(["tong_phut", "ma_lsx"], kind="mergesort")

    station_free = {}
    plan_rows = []
    summary_rows = []

    for priority, (_, order) in enumerate(orders.iterrows(), start=1):
        ma_lsx = order["ma_lsx"]
        qty = float(order["so_luong_ke_hoach"])
        rt = routings[order["ma_san_pham"]]
        job_ready = 0.0
        first_start_ts = None

        for _, st_row in rt.iterrows():
            tram = st_row["ma_tram"]
            dur = _proc_minutes(st_row, qty)
            start_min = max(job_ready, station_free.get(tram, 0.0))
            end_min = round(start_min + dur, 2)
            station_free[tram] = end_min
            job_ready = end_min

            bat_dau_ts = to_str(work_minutes_to_dt(start_day, start_min))
            ket_thuc_ts = to_str(work_minutes_to_dt(start_day, end_min))
            if first_start_ts is None:
                first_start_ts = bat_dau_ts

            plan_rows.append({
                "uu_tien": priority,
                "ma_lsx": ma_lsx,
                "ma_dh": order["ma_dh"],
                "ma_san_pham": order["ma_san_pham"],
                "ma_tram": tram,
                "thu_tu": int(st_row["thu_tu"]),
                "start_min": start_min, "end_min": end_min, "bat_dau_phut": start_min,
                "ket_thuc_phut": end_min,
                "bat_dau": bat_dau_ts,
                "ket_thuc": ket_thuc_ts,
            })

        due_min = due_in_work_minutes(start_day, order["ngay_giao"])
        tre_phut = max(0.0, round(job_ready - due_min, 2))
        done_ts = to_str(work_minutes_to_dt(start_day, job_ready))

        summary_rows.append({
            "uu_tien": priority,
            "ma_lsx": ma_lsx,
            "ma_dh": order["ma_dh"],
            "ma_san_pham": order["ma_san_pham"],
            "so_luong_ke_hoach": int(order["so_luong_ke_hoach"]),
            "bat_dau": first_start_ts,
            "hoan_thanh": done_ts,
            "ket_thuc": done_ts,
            "han_giao": order["ngay_giao"],
            "hoan_thanh_phut": job_ready,
            "tre_phut": tre_phut,
            "tre": tre_phut > 0,
        })

    return pd.DataFrame(plan_rows, columns=plan_cols), pd.DataFrame(summary_rows, columns=sum_cols)


def compare_rules(start_day):
    """So sánh 3 quy tắc: makespan, tổng phút trễ, số lệnh trễ."""
    rows = []
    for r in ("FIFO", "EDD", "SPT"):
        _, summary = schedule_orders(r, start_day)
        makespan = round(float(summary["hoan_thanh_phut"].max()), 2) if not summary.empty else 0.0
        tong_tre = round(float(summary["tre_phut"].sum()), 2) if not summary.empty else 0.0
        so_tre = int((summary["tre_phut"] > 0).sum()) if not summary.empty else 0
        rows.append({
            "quy_tac": r,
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
        lsx_cols = {r[1] for r in conn.execute("PRAGMA table_info(lenh_san_xuat)").fetchall()}
        for idx, (ma_lsx, grp) in enumerate(plan.groupby("ma_lsx", sort=False), start=1):
            uu_tien = int(grp["uu_tien"].iloc[0]) if "uu_tien" in grp.columns else idx
            bat_dau = str(grp["bat_dau"].min())
            ket_thuc = str(grp["ket_thuc"].max())

            sets = ["uu_tien = ?"]
            vals = [uu_tien]
            if "bat_dau_ke_hoach" in lsx_cols:
                sets.append("bat_dau_ke_hoach = ?")
                vals.append(bat_dau)
            if "ket_thuc_ke_hoach" in lsx_cols:
                sets.append("ket_thuc_ke_hoach = ?")
                vals.append(ket_thuc)
            vals.append(ma_lsx)
            conn.execute(f"UPDATE lenh_san_xuat SET {', '.join(sets)} WHERE ma_lsx = ?", tuple(vals))

            cur = conn.execute("SELECT trang_thai FROM lenh_san_xuat WHERE ma_lsx = ?", (ma_lsx,)).fetchone()
            if cur and can_transition(cur["trang_thai"], DA_LAP_LICH):
                change_status(ma_lsx, DA_LAP_LICH, ts=ts, conn=conn)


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
    lsx = fetch_one("SELECT 1 FROM lenh_san_xuat WHERE ma_lsx = ?", (ma_lsx,))
    if not lsx:
        raise ValueError(f"Không tìm thấy lệnh sản xuất {ma_lsx}")

    nv = fetch_one("SELECT * FROM nhan_vien WHERE ma_nv = ?", (ma_nv,))
    if not nv:
        raise ValueError(f"Không tìm thấy nhân viên {ma_nv}")

    skill = fetch_one("SELECT 1 FROM ky_nang WHERE ma_nv = ? AND ma_tram = ?", (ma_nv, ma_tram))
    if not skill:
        raise ValueError(f"Công nhân {ma_nv} không có kỹ năng thực hiện tại trạm {ma_tram}")

    if ma_ca and nv["ma_ca"] != ma_ca:
        raise ValueError(f"Công nhân {ma_nv} thuộc ca {nv['ma_ca']}, không thuộc ca {ma_ca}")

    with transaction() as conn:
        pc_cols = {r[1] for r in conn.execute("PRAGMA table_info(phan_cong)").fetchall()}
        conn.execute("DELETE FROM phan_cong WHERE ma_lsx = ? AND ma_tram = ?", (ma_lsx, ma_tram))
        data = {
            "ma_lsx": ma_lsx,
            "ma_tram": ma_tram,
            "ma_nv": ma_nv,
            "ma_ca": ma_ca or nv["ma_ca"],
            "ngay": ngay,
        }
        cols = [k for k in data if k in pc_cols]
        placeholders = ", ".join(["?"] * len(cols))
        conn.execute(
            f"INSERT INTO phan_cong ({', '.join(cols)}) VALUES ({placeholders})",
            tuple(data[k] for k in cols),
        )


def auto_assign(ma_lsx, ma_ca, ngay):
    """Gán cho mỗi trạm công nhân thành thạo nhất trong ca."""
    lsx = fetch_one("SELECT * FROM lenh_san_xuat WHERE ma_lsx = ?", (ma_lsx,))
    if not lsx:
        raise ValueError(f"Không tìm thấy lệnh sản xuất {ma_lsx}")

    route = get_routing(lsx["ma_san_pham"])
    used_workers = set()
    for _, st_row in route.iterrows():
        tram = st_row["ma_tram"]
        workers = eligible_workers(tram, ma_ca)
        if workers.empty:
            raise ValueError(f"Không có công nhân đủ kỹ năng cho trạm {tram} trong ca {ma_ca}")
        unused = workers[~workers["ma_nv"].isin(used_workers)]
        chosen = unused.iloc[0]["ma_nv"] if not unused.empty else workers.iloc[0]["ma_nv"]
        used_workers.add(chosen)
        assign_worker(ma_lsx, tram, chosen, ma_ca, ngay)


def release_order(ma_lsx, ts=None):
    """Phát lệnh xuống trạm: đủ vật tư và đủ phân công 5 trạm mới được phát."""
    ts = ts or now_str()
    lsx = fetch_one("SELECT * FROM lenh_san_xuat WHERE ma_lsx = ?", (ma_lsx,))
    if not lsx:
        raise ValueError(f"Không tìm thấy lệnh sản xuất {ma_lsx}")
    if not can_transition(lsx["trang_thai"], DA_PHAT_LENH):
        raise ValueError(f"Lệnh {ma_lsx} đang ở trạng thái '{lsx['trang_thai']}', không thể phát lệnh")

    req = material_requirements(ma_lsx)
    if not req.empty and (req["thieu"] > 1e-6).any():
        missing_vt = ", ".join(req[req["thieu"] > 1e-6]["ma_vat_tu"].tolist())
        raise ValueError(f"Không đủ tồn kho vật tư ({missing_vt}) để phát lệnh {ma_lsx}")

    route = get_routing(lsx["ma_san_pham"])
    assigned = query_df("SELECT ma_tram FROM phan_cong WHERE ma_lsx = ?", (ma_lsx,))
    assigned_set = set(assigned["ma_tram"].tolist()) if not assigned.empty else set()
    missing_stations = [t for t in route["ma_tram"].tolist() if t not in assigned_set]
    if missing_stations:
        raise ValueError(f"Chưa phân công đủ công nhân cho các trạm: {', '.join(missing_stations)}")

    change_status(ma_lsx, DA_PHAT_LENH, ts=ts)

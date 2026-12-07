"""M6 Thiết bị, dừng máy và OEE."""
import pandas as pd

from db.database import execute, fetch_one, query_df
from services.common import minutes_between, to_dt


def record_downtime(ma_tb, bat_dau, ket_thuc, ma_nguyen_nhan, ma_lsx=None, ghi_chu=None):
    if not fetch_one("SELECT 1 FROM thiet_bi WHERE ma_tb = ?", (ma_tb,)):
        raise ValueError(f"Không tìm thấy thiết bị {ma_tb}")
    if not fetch_one("SELECT 1 FROM nguyen_nhan_dung WHERE ma_nguyen_nhan = ?", (ma_nguyen_nhan,)):
        raise ValueError(f"Mã nguyên nhân dừng không hợp lệ: {ma_nguyen_nhan}")
    if minutes_between(bat_dau, ket_thuc) <= 0:
        raise ValueError("Thời điểm kết thúc dừng máy phải sau thời điểm bắt đầu")

    execute(
        """INSERT INTO dung_may
           (ma_tb, ma_lsx, thoi_diem_bat_dau, thoi_diem_ket_thuc, ma_nguyen_nhan, ghi_chu)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (ma_tb, ma_lsx, bat_dau, ket_thuc, ma_nguyen_nhan, ghi_chu),
    )


def downtime_summary():
    """Tổng phút dừng theo trạm và nguyên nhân."""
    df = query_df(
        """SELECT tb.ma_tram, d.ma_tb, d.ma_nguyen_nhan,
                  COALESCE(nn.ten_nguyen_nhan, d.ma_nguyen_nhan) AS ten_nguyen_nhan,
                  d.thoi_diem_bat_dau, d.thoi_diem_ket_thuc
           FROM dung_may d
           JOIN thiet_bi tb ON tb.ma_tb = d.ma_tb
           LEFT JOIN nguyen_nhan_dung nn ON nn.ma_nguyen_nhan = d.ma_nguyen_nhan"""
    )
    if df.empty:
        return pd.DataFrame(columns=["ma_tram", "ma_nguyen_nhan", "ten_nguyen_nhan", "so_lan", "tong_phut"])

    df["so_phut"] = df.apply(lambda r: minutes_between(r["thoi_diem_bat_dau"], r["thoi_diem_ket_thuc"]), axis=1)
    res = (
        df.groupby(["ma_tram", "ma_nguyen_nhan", "ten_nguyen_nhan"], as_index=False)
        .agg(so_lan=("so_phut", "count"), tong_phut=("so_phut", "sum"))
        .sort_values(["tong_phut", "ma_tram"], ascending=[False, True])
        .reset_index(drop=True)
    )
    res["tong_phut"] = res["tong_phut"].round(2)
    return res


def _overlap(a0, a1, b0, b1):
    s, e = max(to_dt(a0), to_dt(b0)), min(to_dt(a1), to_dt(b1))
    return max(0.0, (e - s).total_seconds() / 60)


def calc_oee(ma_tram, tu, den):
    """OEE = A x P x Q của một trạm trong khoảng [tu, den]."""
    planned_min = max(0.0, float(minutes_between(tu, den)))
    if planned_min <= 0:
        return {"A": 0.0, "P": 0.0, "Q": 0.0, "OEE": 0.0, "planned_min": 0.0, "downtime_min": 0.0, "run_min": 0.0}

    dt_df = query_df(
        """SELECT d.thoi_diem_bat_dau, d.thoi_diem_ket_thuc
           FROM dung_may d
           JOIN thiet_bi tb ON tb.ma_tb = d.ma_tb
           WHERE tb.ma_tram = ? AND d.thoi_diem_ket_thuc > ? AND d.thoi_diem_bat_dau < ?""",
        (ma_tram, tu, den),
    )
    downtime_min = sum(_overlap(r["thoi_diem_bat_dau"], r["thoi_diem_ket_thuc"], tu, den) for _, r in dt_df.iterrows())
    run_min = max(0.0, planned_min - downtime_min)
    A = run_min / planned_min if planned_min > 0 else 0.0

    logs = query_df(
        """SELECT n.so_luong_dat, n.so_luong_loi, q.thoi_gian_chuan_phut
           FROM nhat_ky_cong_doan n
           JOIN lenh_san_xuat l ON l.ma_lsx = n.ma_lsx
           JOIN quy_trinh q ON q.ma_san_pham = l.ma_san_pham AND q.ma_tram = n.ma_tram
           WHERE n.ma_tram = ?
             AND COALESCE(n.thoi_diem_ket_thuc, ?) > ?
             AND n.thoi_diem_bat_dau < ?""",
        (ma_tram, den, tu, den),
    )

    total_good = int(logs["so_luong_dat"].sum()) if not logs.empty else 0
    total_bad = int(logs["so_luong_loi"].sum()) if not logs.empty else 0
    total_parts = total_good + total_bad
    ideal_run_min = float(((logs["so_luong_dat"] + logs["so_luong_loi"]) * logs["thoi_gian_chuan_phut"]).sum()) if not logs.empty else 0.0

    P = (ideal_run_min / run_min) if run_min > 0 else 0.0
    Q = (total_good / total_parts) if total_parts > 0 else 0.0
    OEE = A * P * Q

    return {
        "A": round(A, 6),
        "P": round(P, 6),
        "Q": round(Q, 6),
        "OEE": round(OEE, 6),
        "planned_min": round(planned_min, 2),
        "downtime_min": round(downtime_min, 2),
        "run_min": round(run_min, 2),
    }

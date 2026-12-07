"""M5 Quản lý chất lượng."""
import pandas as pd

from db.database import execute, fetch_one, query_df
from services.common import now_str


def record_inspection(ma_lsx, ma_tram, so_mau, so_dat, ma_loi=None, so_luong_loi=0, ma_nv_qc=None, ts=None):
    """Ghi kết quả kiểm tra; số đạt + số lỗi không vượt số mẫu; có lỗi thì bắt buộc mã lỗi."""
    ts = ts or now_str()
    so_mau = int(so_mau)
    so_dat = int(so_dat)
    so_luong_loi = int(so_luong_loi or 0)

    if so_mau <= 0:
        raise ValueError("Số mẫu phải lớn hơn 0")
    if so_dat < 0 or so_luong_loi < 0 or (so_dat + so_luong_loi) > so_mau:
        raise ValueError("Số đạt + số lỗi không hợp lệ hoặc vượt quá số mẫu")
    if so_luong_loi > 0 and not ma_loi:
        raise ValueError("Khi có sản phẩm lỗi bắt buộc phải chọn mã lỗi")

    if not fetch_one("SELECT 1 FROM lenh_san_xuat WHERE ma_lsx = ?", (ma_lsx,)):
        raise ValueError(f"Không tìm thấy lệnh sản xuất {ma_lsx}")
    if ma_loi and not fetch_one("SELECT 1 FROM ma_loi WHERE ma_loi = ?", (ma_loi,)):
        raise ValueError(f"Mã lỗi không tồn tại: {ma_loi}")

    ket_luan = "Đạt" if so_luong_loi == 0 else "Không đạt"
    execute(
        """INSERT INTO kiem_tra_chat_luong
           (ma_lsx, ma_tram, thoi_diem, so_mau, so_dat, ma_loi, so_luong_loi, ket_luan, ma_nv_qc)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (ma_lsx, ma_tram, ts, so_mau, so_dat, ma_loi if so_luong_loi > 0 else None, so_luong_loi, ket_luan, ma_nv_qc),
    )


def pareto_defects():
    """Pareto lỗi: số lượng theo mã lỗi, sắp giảm dần, kèm tỷ lệ tích lũy."""
    df = query_df(
        """SELECT k.ma_loi, COALESCE(m.ten_loi, k.ma_loi) AS ten_loi,
                  SUM(k.so_luong_loi) AS so_luong
           FROM kiem_tra_chat_luong k
           LEFT JOIN ma_loi m ON m.ma_loi = k.ma_loi
           WHERE k.so_luong_loi > 0 AND k.ma_loi IS NOT NULL
           GROUP BY k.ma_loi, m.ten_loi
           ORDER BY so_luong DESC, k.ma_loi"""
    )
    if df.empty:
        return pd.DataFrame(columns=["ma_loi", "ten_loi", "so_luong", "ty_le_pct", "tich_luy_pct"])

    tong = float(df["so_luong"].sum())
    df["ty_le_pct"] = (df["so_luong"] / tong * 100.0).round(2)
    df["tich_luy_pct"] = df["ty_le_pct"].cumsum().round(2)
    return df


def defect_rate_by_station():
    """Tỷ lệ lỗi theo trạm = số lỗi / (số đạt + số lỗi) từ nhật ký công đoạn."""
    df = query_df(
        """SELECT t.ma_tram, t.ten_tram,
                  COALESCE(SUM(n.so_luong_dat), 0) AS so_dat,
                  COALESCE(SUM(n.so_luong_loi), 0) AS so_loi
           FROM tram t
           LEFT JOIN nhat_ky_cong_doan n ON n.ma_tram = t.ma_tram
           GROUP BY t.ma_tram, t.ten_tram
           ORDER BY t.ma_tram"""
    )
    if df.empty:
        return pd.DataFrame(columns=["ma_tram", "ten_tram", "so_dat", "so_loi", "tong", "ty_le_loi"])

    df["tong"] = df["so_dat"] + df["so_loi"]
    df["ty_le_loi"] = df.apply(lambda r: round(r["so_loi"] / r["tong"], 4) if r["tong"] > 0 else 0.0, axis=1)
    return df


def quality_alerts(threshold=0.05):
    """Trạm có tỷ lệ lỗi vượt ngưỡng (mặc định 5%, Bước 3 mục 5.5)."""
    df = defect_rate_by_station()
    if df.empty:
        return df
    return df[df["ty_le_loi"] > float(threshold)].reset_index(drop=True)

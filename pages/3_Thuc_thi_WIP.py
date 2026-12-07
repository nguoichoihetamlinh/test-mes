import streamlit as st

from db.database import fetch_one, query_df
from services import execution as X, planning as P
from services.common import now_str
from simulator import station_sim as S
from ui import require_role, show_error

st.set_page_config(page_title="Thực thi, WIP", layout="wide")
require_role("Tổ trưởng ca", "Công nhân vận hành")
st.title("M3 Theo dõi WIP, truy xuất và M4 Thu thập dữ liệu")

# ---------------------------------------------------------------------------
# 1. Mô phỏng chạy dây chuyền cho các lệnh Đã phát lệnh
# ---------------------------------------------------------------------------
with st.expander("Chạy mô phỏng 5 trạm tự động (cho các lệnh Đã phát lệnh)", expanded=False):
    c1, c2, c3 = st.columns([2, 1, 1])
    with c1:
        sim_start = st.text_input("Thời điểm bắt đầu mô phỏng (YYYY-MM-DD HH:MM:SS)", value=now_str())
    with c2:
        sim_seed = st.number_input("Hạt giống (seed)", min_value=0, value=42, step=1)
    with c3:
        st.write("")
        st.write("")
        if st.button("Chạy mô phỏng", type="primary", use_container_width=True):
            res = show_error(S.simulate_released, sim_start.strip(), int(sim_seed))
            if res is not None:
                if res:
                    st.success(f"Đã mô phỏng hoàn tất {len(res)} lệnh sản xuất: {', '.join(res.keys())}")
                else:
                    st.warning("Hiện chưa có lệnh nào ở trạng thái 'Đã phát lệnh' để mô phỏng.")
                st.rerun()

# ---------------------------------------------------------------------------
# 2. M3 Theo dõi bán thành phẩm (WIP)
# ---------------------------------------------------------------------------
st.subheader("1. Bảng theo dõi bán thành phẩm (WIP)")
df_wip = X.wip_status()

k1, k2, k3 = st.columns(3)
k1.metric("Lệnh đang triển khai", len(df_wip))
k2.metric("Tổng sản phẩm đang dở dang (WIP)", int(df_wip["so_luong_wip"].sum()) if not df_wip.empty else 0)
k3.metric(
    "Lệnh đang gia công tại trạm",
    int((df_wip["tinh_trang_tram"] == "Đang gia công").sum()) if not df_wip.empty else 0,
)

if df_wip.empty:
    st.info("Hiện không có lệnh sản xuất nào đang chạy hoặc chờ vào trạm.")
else:
    st.dataframe(df_wip, use_container_width=True, hide_index=True)

st.divider()

# ---------------------------------------------------------------------------
# 3. M4 Thu thập dữ liệu công đoạn (Bắt đầu / Kết thúc)
# ---------------------------------------------------------------------------
st.subheader("2. Ghi nhận thực thi công đoạn tại trạm")
active_orders = query_df(
    """SELECT l.ma_lsx, l.ma_san_pham, s.ten_san_pham, l.trang_thai, l.so_luong_ke_hoach
       FROM lenh_san_xuat l
       JOIN san_pham s ON s.ma_san_pham = l.ma_san_pham
       WHERE l.trang_thai IN (?, ?, ?)
       ORDER BY COALESCE(l.uu_tien, 999), l.ma_lsx""",
    (P.DA_PHAT_LENH, P.DANG_SX, P.TAM_DUNG),
)

if active_orders.empty:
    st.info("Chưa có lệnh ở trạng thái 'Đã phát lệnh' hoặc 'Đang sản xuất' để ghi nhận công đoạn.")
else:
    labels = {
        r["ma_lsx"]: f"{r['ma_lsx']} — {r['ten_san_pham']} ({r['trang_thai']}, KH: {r['so_luong_ke_hoach']})"
        for _, r in active_orders.iterrows()
    }
    selected_lsx = st.selectbox(
        "Chọn lệnh sản xuất cần thao tác",
        options=list(labels.keys()),
        format_func=lambda k: labels[k],
    )
    nxt_tram = X.next_station(selected_lsx)

    if nxt_tram is None:
        st.success(f"Lệnh {selected_lsx} đã hoàn thành toàn bộ các trạm trên quy trình.")
    else:
        tram_info = fetch_one("SELECT ten_tram FROM tram WHERE ma_tram = ?", (nxt_tram,))
        ten_tram = tram_info["ten_tram"] if tram_info else nxt_tram
        qty_in = X.input_quantity(selected_lsx, nxt_tram)
        cur_status = active_orders.set_index("ma_lsx").loc[selected_lsx, "trang_thai"]

        m1, m2, m3 = st.columns(3)
        m1.metric("Trạm kế tiếp", f"{nxt_tram} — {ten_tram}")
        m2.metric("Số lượng vào trạm", int(qty_in))
        m3.metric("Trạng thái lệnh", cur_status)

        if cur_status == P.DANG_SX:
            if st.button("Tạm dừng lệnh (sự cố)"):
                if show_error(P.change_status, selected_lsx, P.TAM_DUNG) is not None:
                    st.warning(f"Đã tạm dừng lệnh {selected_lsx}.")
                    st.rerun()

        if cur_status == P.TAM_DUNG:
            st.error(f"Lệnh {selected_lsx} đang TẠM DỪNG — không thể báo bắt đầu/kết thúc công đoạn mới.")
            if st.button("Tiếp tục sản xuất", type="primary"):
                if show_error(P.change_status, selected_lsx, P.DANG_SX) is not None:
                    st.success(f"Đã khôi phục sản xuất cho lệnh {selected_lsx}.")
                    st.rerun()
        else:
            running = fetch_one(
                """SELECT * FROM nhat_ky_cong_doan
                   WHERE ma_lsx = ? AND ma_tram = ? AND thoi_diem_ket_thuc IS NULL
                   ORDER BY id DESC LIMIT 1""",
                (selected_lsx, nxt_tram),
            )

            if running is None:
                workers = P.eligible_workers(nxt_tram)
                pc = fetch_one("SELECT ma_nv FROM phan_cong WHERE ma_lsx = ? AND ma_tram = ?", (selected_lsx, nxt_tram))
                worker_opts = workers["ma_nv"].tolist() if not workers.empty else []
                worker_labels = {
                    r["ma_nv"]: f"{r['ma_nv']} — {r['ho_ten']} (Ca {r['ma_ca']}, bậc {r['muc_thanh_thao']})"
                    for _, r in workers.iterrows()
                }
                default_idx = worker_opts.index(pc["ma_nv"]) if (pc and pc["ma_nv"] in worker_opts) else 0

                with st.form("form_start_op"):
                    f1, f2 = st.columns(2)
                    with f1:
                        chosen_nv = st.selectbox(
                            "Công nhân thực hiện",
                            options=worker_opts,
                            index=default_idx if worker_opts else None,
                            format_func=lambda k: worker_labels.get(k, k),
                        )
                    with f2:
                        ts_start = st.text_input("Thời điểm bắt đầu", value=now_str())

                    if st.form_submit_button("Bắt đầu công đoạn", type="primary"):
                        log_id = show_error(X.start_operation, selected_lsx, nxt_tram, ts_start.strip(), chosen_nv)
                        if log_id is not None:
                            st.success(f"Đã bắt đầu trạm {nxt_tram} cho lệnh {selected_lsx} (Nhật ký #{log_id}).")
                            st.rerun()
            else:
                st.warning(
                    f"Công đoạn tại trạm **{nxt_tram}** đang chạy (Nhật ký #{running['id']}, "
                    f"bắt đầu lúc `{running['thoi_diem_bat_dau']}`, công nhân: `{running['ma_nv'] or 'Chưa gán'}`)."
                )
                with st.form("form_finish_op"):
                    f1, f2, f3 = st.columns(3)
                    with f1:
                        so_dat = st.number_input("Số lượng đạt", min_value=0, max_value=int(qty_in), value=int(qty_in), step=1)
                    with f2:
                        so_loi = st.number_input("Số lượng lỗi", min_value=0, max_value=int(qty_in), value=0, step=1)
                    with f3:
                        ts_end = st.text_input("Thời điểm kết thúc", value=now_str())

                    if st.form_submit_button("Kết thúc công đoạn", type="primary"):
                        ok = show_error(
                            lambda: (X.finish_operation(running["id"], int(so_dat), int(so_loi), ts_end.strip()), True)[1]
                        )
                        if ok:
                            st.success(f"Đã kết thúc trạm {nxt_tram} (Đạt: {so_dat}, Lỗi: {so_loi}).")
                            st.rerun()

st.divider()

# ---------------------------------------------------------------------------
# 4. Truy xuất nguồn gốc (Theo lệnh sản xuất & Theo lô vật tư)
# ---------------------------------------------------------------------------
st.subheader("3. Truy xuất nguồn gốc (Genealogy)")
tab_order, tab_lot = st.tabs(["Truy xuất theo lệnh sản xuất", "Truy xuất theo lô vật tư"])

with tab_order:
    all_orders = query_df(
        """SELECT l.ma_lsx, l.ma_san_pham, s.ten_san_pham, l.trang_thai
           FROM lenh_san_xuat l
           JOIN san_pham s ON s.ma_san_pham = l.ma_san_pham
           ORDER BY l.ma_lsx DESC"""
    )
    if all_orders.empty:
        st.info("Chưa có lệnh sản xuất nào trong cơ sở dữ liệu.")
    else:
        ord_labels = {
            r["ma_lsx"]: f"{r['ma_lsx']} — {r['ten_san_pham']} [{r['trang_thai']}]"
            for _, r in all_orders.iterrows()
        }
        trace_lsx = st.selectbox(
            "Chọn mã lệnh sản xuất",
            options=list(ord_labels.keys()),
            format_func=lambda k: ord_labels[k],
            key="trace_lsx_select",
        )
        data = show_error(X.trace_order, trace_lsx)
        if data:
            for k, df_part in data.items():
                st.markdown(f"**{k}**")
                st.dataframe(df_part, use_container_width=True, hide_index=True)

with tab_lot:
    all_lots = query_df(
        """SELECT lv.ma_lo, lv.ma_vat_tu, vt.ten_vat_tu, vt.don_vi, ncc.ten_ncc,
                  lv.so_chung_chi, lv.ngay_nhap, lv.so_luong_nhap, lv.so_luong_con
           FROM lo_vat_tu lv
           JOIN vat_tu vt ON vt.ma_vat_tu = lv.ma_vat_tu
           LEFT JOIN nha_cung_cap ncc ON ncc.ma_ncc = lv.ma_ncc
           ORDER BY lv.ma_lo"""
    )
    if all_lots.empty:
        st.info("Chưa có dữ liệu lô vật tư.")
    else:
        lot_labels = {
            r["ma_lo"]: f"{r['ma_lo']} — {r['ten_vat_tu']} (Nhập: {r['ngay_nhap']}, Còn: {r['so_luong_con']})"
            for _, r in all_lots.iterrows()
        }
        trace_ma_lo = st.selectbox(
            "Chọn mã lô vật tư",
            options=list(lot_labels.keys()),
            format_func=lambda k: lot_labels[k],
            key="trace_lot_select",
        )
        lot_df = show_error(X.trace_lot, trace_ma_lo)
        if lot_df is not None:
            l_info = all_lots.set_index("ma_lo").loc[trace_ma_lo]
            st.caption(
                f"Vật tư: **{l_info['ten_vat_tu']}** | Nhà cung cấp: **{l_info['ten_ncc']}** | "
                f"Số chứng chỉ: **{l_info['so_chung_chi'] or 'Không có'}** | "
                f"Nhập: **{l_info['so_luong_nhap']} {l_info['don_vi']}** | "
                f"Tồn còn lại: **{l_info['so_luong_con']} {l_info['don_vi']}**"
            )
            if lot_df.empty:
                st.info("Lô vật tư này chưa được xuất dùng cho lệnh sản xuất nào.")
            else:
                r1, r2, r3 = st.columns(3)
                r1.metric("Số lệnh bị ảnh hưởng", lot_df["ma_lsx"].nunique())
                r2.metric("Khách hàng cần thông báo", lot_df["ma_kh"].nunique())
                r3.metric("Tổng sản phẩm liên quan", int(lot_df["so_luong_ke_hoach"].sum()))

                st.dataframe(lot_df, use_container_width=True, hide_index=True)
                st.download_button(
                    "Xuất danh sách thu hồi (CSV)",
                    data=lot_df.to_csv(index=False).encode("utf-8-sig"),
                    file_name=f"thu_hoi_{trace_ma_lo}.csv",
                    mime="text/csv",
                )
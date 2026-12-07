import plotly.express as px
import streamlit as st

from db.database import query_df
from services import planning as P
from ui import require_role, show_error

st.set_page_config(page_title="Điều độ", layout="wide")
require_role("Kế hoạch viên", "Tổ trưởng ca")
st.title("M2 Lệnh sản xuất và điều độ")

# 1. Đơn hàng trạng thái 'mới' -> Tạo lệnh sản xuất
st.subheader("1. Lập lệnh từ đơn hàng mới")
dh_moi = query_df("SELECT * FROM don_hang WHERE LOWER(trang_thai) = 'mới' ORDER BY ngay_dat, ma_dh")
if dh_moi.empty:
    st.info("Hiện không có đơn hàng nào ở trạng thái 'mới'.")
else:
    st.dataframe(dh_moi, width="stretch", hide_index=True)
    col1, col2, col3 = st.columns([2, 1, 1.3])
    with col1:
        ma_dh = st.selectbox("Chọn đơn hàng cần lập lệnh", dh_moi["ma_dh"].tolist())
    with col2:
        st.write("")
        st.write("")
        if st.button("Tạo lệnh sản xuất", width="stretch"):
            ma_lsx = show_error(P.create_work_order, ma_dh)
            if ma_lsx:
                st.success(f"Đã tạo lệnh sản xuất {ma_lsx} từ đơn {ma_dh}")
                st.rerun()
    with col3:
        st.write("")
        st.write("")
        if st.button("Tạo lệnh cho tất cả đơn mới", type="primary", width="stretch"):
            da_tao = 0
            for m in dh_moi["ma_dh"]:
                if show_error(P.create_work_order, m) is not None:
                    da_tao += 1
            if da_tao > 0:
                st.rerun()

st.divider()

# 2 & 3 & 4. So sánh quy tắc, lập lịch flow shop, biểu đồ Gantt và Lưu lịch
st.subheader("2. Lập lịch sản xuất & So sánh quy tắc điều độ")
start_day = st.date_input("Ngày bắt đầu sản xuất", value="2026-11-10")
start_day_str = str(start_day)

cmp_df = P.compare_rules(start_day_str)
st.dataframe(cmp_df, width="stretch", hide_index=True)

rule = st.radio(
    "Chọn quy tắc điều độ",
    options=list(P.RULES.keys()),
    format_func=lambda k: f"{k} — {P.RULES[k]}",
    horizontal=True,
)

plan, summary = P.schedule_orders(rule, start_day_str)
if plan.empty:
    st.info("Chưa có lệnh sản xuất nào ở trạng thái 'Mới tạo' hoặc 'Đã lập lịch' để xếp lịch.")
else:
    st.markdown("**Bảng tổng hợp tiến độ từng lệnh**")
    st.dataframe(summary, width="stretch", hide_index=True)

    fig = px.timeline(
        plan.sort_values(["ma_tram", "start_min"]),
        x_start="bat_dau",
        x_end="ket_thuc",
        y="ma_tram",
        color="ma_lsx",
        hover_data=["ma_san_pham", "ten_cong_doan", "uu_tien"],
        title=f"Biểu đồ Gantt theo quy tắc {rule}",
    )
    fig.update_yaxes(autorange="reversed")
    st.plotly_chart(fig, use_container_width=True)

    if st.button("Lưu lịch điều độ"):
        if show_error(P.save_schedule, plan) is not None:
            st.success("Đã lưu lịch điều độ và cập nhật trạng thái các lệnh sang 'Đã lập lịch'.")
            st.rerun()

st.divider()

# 5. Kiểm tra vật tư, phân công công nhân và phát lệnh
st.subheader("3. Chuẩn bị vật tư, phân công nhân lực & Phát lệnh")
lsx_df = query_df(
    """SELECT ma_lsx, ma_dh, ma_san_pham, so_luong_ke_hoach, trang_thai, uu_tien, bat_dau_kh, ket_thuc_kh
       FROM lenh_san_xuat
       ORDER BY ma_lsx DESC"""
)
if lsx_df.empty:
    st.info("Chưa có lệnh sản xuất nào trong hệ thống.")
else:
    st.dataframe(lsx_df, width="stretch", hide_index=True)
    scheduled_df = lsx_df[lsx_df["trang_thai"] == P.DA_LAP_LICH]
    if scheduled_df.empty:
        st.info("Cần lưu lịch cho ít nhất một lệnh sang trạng thái 'Đã lập lịch' để phân công và phát lệnh.")
    else:
        selected_lsx = st.selectbox("Chọn lệnh 'Đã lập lịch'", scheduled_df["ma_lsx"].tolist())

        st.markdown("**Nhu cầu vật tư theo BOM**")
        req_df = P.material_requirements(selected_lsx)
        st.dataframe(req_df, width="stretch", hide_index=True)

        c1, c2, c3 = st.columns([1.5, 1.5, 2])
        with c1:
            ma_ca = st.selectbox("Chọn ca làm việc", ["CA1", "CA2"])
        with c2:
            ngay_pc = st.date_input("Ngày phân công", value=start_day, key="ngay_pc")
        with c3:
            st.write("")
            st.write("")
            b1, b2 = st.columns(2)
            with b1:
                if st.button("Tự phân công"):
                    res = show_error(P.auto_assign, selected_lsx, ma_ca, str(ngay_pc))
                    if res is not None:
                        st.success(f"Đã tự động phân công đủ 5 trạm cho {selected_lsx}")
                        st.rerun()
            with b2:
                if st.button("Phát lệnh"):
                    if show_error(P.release_order, selected_lsx) is not None:
                        st.success(f"Đã phát lệnh {selected_lsx} xuống dây chuyền sản xuất!")
                        st.rerun()

        pc_cur = query_df(
            """SELECT p.ma_tram, p.ma_nv, n.ho_ten, p.ma_ca, p.ngay
               FROM phan_cong p
               LEFT JOIN nhan_vien n ON n.ma_nv = p.ma_nv
               WHERE p.ma_lsx = ?
               ORDER BY p.ma_tram""",
            (selected_lsx,),
        )
        if not pc_cur.empty:
            st.markdown("**Danh sách công nhân đã phân công cho lệnh**")
            st.dataframe(pc_cur, width="stretch", hide_index=True)
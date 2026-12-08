import io

import pandas as pd
import plotly.express as px
import streamlit as st

from db.database import query_df
from services import planning as P
from ui import require_role, show_error

st.set_page_config(page_title="Điều độ", layout="wide")
require_role("Kế hoạch viên", "Tổ trưởng ca")
st.title("M2 Lệnh sản xuất và điều độ")


def _get_export_schedule_df(plan_calc: pd.DataFrame) -> pd.DataFrame:
    """Gộp lịch điều độ hiện tại với các lệnh đã lưu/đã phát hành trong DB để xuất đầy đủ."""
    saved_df = query_df(
        """SELECT l.ma_lsx, l.ma_dh, l.ma_san_pham, l.uu_tien,
                  q.ma_tram, q.ten_cong_doan,
                  l.bat_dau_kh AS bat_dau, l.ket_thuc_kh AS ket_thuc,
                  ROUND(
                      CAST(REPLACE(COALESCE(q.thoi_gian_chuan_bi_phut, 0), ',', '.') AS REAL)
                      + CAST(REPLACE(COALESCE(q.thoi_gian_chuan_phut, 0), ',', '.') AS REAL)
                      * COALESCE(l.so_luong_ke_hoach, 0),
                      2
                  ) AS thoi_gian_phut
           FROM lenh_san_xuat l
           JOIN quy_trinh q ON q.ma_san_pham = l.ma_san_pham
           WHERE l.trang_thai IN ('Đã lập lịch', 'Đã phát hành', 'Đang sản xuất', 'Hoàn thành')
           ORDER BY l.uu_tien, l.ma_lsx, q.ma_tram"""
    )

    if plan_calc.empty and saved_df.empty:
        return pd.DataFrame()
    if saved_df.empty:
        return plan_calc.copy()
    if plan_calc.empty:
        return saved_df

    saved_lsx = set(saved_df["ma_lsx"].unique())
    unsaved_df = plan_calc[~plan_calc["ma_lsx"].isin(saved_lsx)].copy()
    if unsaved_df.empty:
        return saved_df
    return pd.concat([saved_df, unsaved_df], ignore_index=True)


def _build_export_bytes(plan_calc: pd.DataFrame) -> tuple[bytes, str, str]:
    """Tạo file xuất kế hoạch điều độ kèm phân công nhân lực (.xlsx tự giãn cột, dự phòng .csv)."""
    base_df = _get_export_schedule_df(plan_calc)
    pc_all = query_df(
        """SELECT p.ma_lsx, p.ma_tram, p.ma_nv, n.ho_ten, p.ma_ca, p.ngay
           FROM phan_cong p LEFT JOIN nhan_vien n ON n.ma_nv = p.ma_nv"""
    )
    wanted_cols = [
        c
        for c in [
            "ma_lsx",
            "ma_dh",
            "ma_san_pham",
            "uu_tien",
            "ma_tram",
            "ten_cong_doan",
            "bat_dau",
            "ket_thuc",
            "thoi_gian_phut",
        ]
        if c in base_df.columns
    ]
    export_df = base_df[wanted_cols].merge(pc_all, on=["ma_lsx", "ma_tram"], how="left")

    for col_fill, default_val in [
        ("ma_nv", "Chưa phân công"),
        ("ho_ten", "Chưa phân công"),
        ("ma_ca", "-"),
        ("ngay", "-"),
    ]:
        if col_fill in export_df.columns:
            export_df[col_fill] = export_df[col_fill].fillna(default_val)

    rename_map = {
        "ma_lsx": "Mã lệnh SX",
        "ma_dh": "Mã đơn hàng",
        "ma_san_pham": "Mã sản phẩm",
        "uu_tien": "Thứ tự ưu tiên",
        "ma_tram": "Mã trạm",
        "ten_cong_doan": "Tên công đoạn",
        "bat_dau": "Bắt đầu kế hoạch",
        "ket_thuc": "Kết thúc kế hoạch",
        "thoi_gian_phut": "Thời gian (phút)",
        "ma_nv": "Mã công nhân",
        "ho_ten": "Họ tên công nhân",
        "ma_ca": "Ca làm việc",
        "ngay": "Ngày phân công",
    }
    export_df = export_df.rename(columns=rename_map)

    try:
        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as writer:
            export_df.to_excel(writer, index=False, sheet_name="Ke_hoach_dieu_do")
            ws = writer.sheets["Ke_hoach_dieu_do"]
            for idx, col_name in enumerate(export_df.columns, start=1):
                max_len = max(
                    len(str(col_name)),
                    export_df[col_name].astype(str).map(len).max() if not export_df.empty else 0,
                )
                col_letter = ws.cell(row=1, column=idx).column_letter
                ws.column_dimensions[col_letter].width = max_len + 4
        return (
            buf.getvalue(),
            "xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    except Exception:
        csv_bytes = export_df.to_csv(index=False, sep=";").encode("utf-8-sig")
        return csv_bytes, "csv", "text/csv"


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

# 2. So sánh quy tắc, lập lịch flow shop, Gantt, Hiệu suất trạm & Xuất file kế hoạch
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
plan_calc = (
    plan.assign(thoi_gian_phut=plan["end_min"] - plan["start_min"])
    if not plan.empty
    else pd.DataFrame()
)

if plan.empty:
    st.info("Chưa có lệnh sản xuất nào ở trạng thái 'Mới tạo' hoặc 'Đã lập lịch' để xếp lịch mới.")
else:
    st.markdown("**Bảng tổng hợp tiến độ từng lệnh**")
    st.dataframe(summary, width="stretch", hide_index=True)

    # Hiển thị song song Biểu đồ Gantt (trái) và Hiệu suất tải từng trạm (phải)
    gantt_col, util_col = st.columns([2.2, 1])
    with gantt_col:
        fig = px.timeline(
            plan_calc.sort_values(["ma_tram", "start_min"]),
            x_start="bat_dau",
            x_end="ket_thuc",
            y="ma_tram",
            color="ma_lsx",
            hover_data=["ma_san_pham", "ten_cong_doan", "uu_tien"],
            title=f"Biểu đồ Gantt theo quy tắc {rule}",
        )
        fig.update_yaxes(autorange="reversed")
        st.plotly_chart(fig, use_container_width=True)

    with util_col:
        makespan = float(plan_calc["end_min"].max()) if not plan_calc.empty else 1.0
        util_df = (
            plan_calc.groupby("ma_tram", as_index=False)["thoi_gian_phut"]
            .sum()
            .sort_values("ma_tram")
        )
        util_df["hieu_suat_pct"] = (util_df["thoi_gian_phut"] / makespan * 100).round(1)
        fig_util = px.bar(
            util_df,
            x="ma_tram",
            y="hieu_suat_pct",
            text="hieu_suat_pct",
            title="Hiệu suất tải trạm (%)",
            labels={"ma_tram": "Trạm", "hieu_suat_pct": "Tải (%)"},
        )
        fig_util.update_traces(texttemplate="%{text}%", textposition="outside")
        fig_util.update_yaxes(range=[0, 115])
        st.plotly_chart(fig_util, use_container_width=True)

# Nút lưu lịch & tải phiếu điều độ luôn hiển thị nếu có kế hoạch mới hoặc đã lưu
export_preview = _get_export_schedule_df(plan_calc)
if not plan.empty or not export_preview.empty:
    btn_save_col, btn_export_col, _ = st.columns([1.2, 1.5, 2])
    with btn_save_col:
        if not plan.empty and st.button("Lưu lịch điều độ", type="primary", width="stretch"):
            if show_error(P.save_schedule, plan) is not None:
                st.success("Đã lưu lịch điều độ và cập nhật trạng thái các lệnh sang 'Đã lập lịch'.")
                st.rerun()
    with btn_export_col:
        file_bytes, file_ext, mime_type = _build_export_bytes(plan_calc)
        st.download_button(
            label=f"Tải phiếu điều độ (.{file_ext})",
            data=file_bytes,
            file_name=f"ke_hoach_dieu_do_{rule}_{start_day_str}.{file_ext}",
            mime=mime_type,
            width="stretch",
        )

st.divider()

# 3. Kiểm tra vật tư, phân công công nhân (Tự động + Thủ công) và phát lệnh
st.subheader("3. Chuẩn bị vật tư, phân công nhân lực & Phát lệnh")
lsx_df = query_df(
    """SELECT ma_lsx, ma_dh, ma_san_pham, so_luong_ke_hoach, trang_thai, uu_tien, bat_dau_kh, ket_thuc_kh
       FROM lenh_san_xuat
       ORDER BY uu_tien, ma_lsx"""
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

        c1, c2, c3 = st.columns([1.2, 1.3, 2.5])
        with c1:
            ma_ca = st.selectbox("Chọn ca làm việc", ["CA1", "CA2"])
        with c2:
            ngay_pc = st.date_input("Ngày phân công", value=start_day, key="ngay_pc")
        with c3:
            st.write("")
            st.write("")
            b1, b2, b3 = st.columns([1.1, 1.3, 1])
            with b1:
                if st.button("Tự phân công", width="stretch"):
                    res = show_error(P.auto_assign, selected_lsx, ma_ca, str(ngay_pc))
                    if res is not None:
                        st.success(f"Đã tự động phân công đủ 5 trạm cho {selected_lsx}")
                        st.rerun()
            with b2:
                if st.button("Phân công tất cả", width="stretch"):
                    ok_cnt = 0
                    for m_lsx in scheduled_df["ma_lsx"]:
                        if show_error(P.auto_assign, m_lsx, ma_ca, str(ngay_pc)) is not None:
                            ok_cnt += 1
                    if ok_cnt > 0:
                        st.success(f"Đã tự động phân công cho {ok_cnt} lệnh!")
                        st.rerun()
            with b3:
                if st.button("Phát lệnh", type="primary", width="stretch"):
                    pc_check = query_df("SELECT COUNT(*) AS cnt FROM phan_cong WHERE ma_lsx = ?", (selected_lsx,))
                    if int(pc_check["cnt"].iloc[0]) == 0:
                        st.warning(f"Lệnh {selected_lsx} chưa phân công công nhân! Hãy bấm 'Tự phân công' trước khi phát lệnh.")
                    elif show_error(P.release_order, selected_lsx) is not None:
                        st.success(f"Đã phát lệnh {selected_lsx} xuống dây chuyền sản xuất!")
                        st.rerun()

        # Phân công thủ công từng trạm theo ma trận kỹ năng
        with st.expander("Điều chỉnh / Phân công thủ công từng trạm"):
            tram_list = query_df("SELECT ma_tram, ten_tram FROM tram ORDER BY thu_tu_tren_day_chuyen")
            if not tram_list.empty:
                m1, m2, m3 = st.columns([1.2, 2, 1])
                with m1:
                    sel_tram = st.selectbox(
                        "Chọn trạm",
                        tram_list["ma_tram"].tolist(),
                        format_func=lambda t: f"{t} — {tram_list.loc[tram_list.ma_tram == t, 'ten_tram'].values[0]}",
                    )
                with m2:
                    elig_df = P.eligible_workers(sel_tram, ma_ca)
                    if elig_df.empty:
                        st.warning(f"Ca {ma_ca} không có công nhân đạt kỹ năng trạm {sel_tram}")
                        sel_nv = None
                    else:
                        nv_options = elig_df["ma_nv"].tolist()
                        sel_nv = st.selectbox(
                            f"Công nhân đạt kỹ năng tại {sel_tram} ({ma_ca})",
                            nv_options,
                            format_func=lambda nv: (
                                f"{nv} — {elig_df.loc[elig_df.ma_nv == nv, 'ho_ten'].values[0]} "
                                f"(Mức {elig_df.loc[elig_df.ma_nv == nv, 'muc_thanh_thao'].values[0]})"
                            ),
                        )
                with m3:
                    st.write("")
                    st.write("")
                    if sel_nv and st.button("Gán công nhân", width="stretch"):
                        if show_error(P.assign_worker, selected_lsx, sel_tram, sel_nv, ma_ca, str(ngay_pc)) is not None:
                            st.success(f"Đã gán {sel_nv} vào trạm {sel_tram}")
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

st.divider()

# 4. Xử lý sự cố điều độ (Tạm dừng / Hủy lệnh) & Truy vết lịch sử trạng thái
st.subheader("4. Điều khiển trạng thái lệnh & Truy vết lịch sử")
if lsx_df.empty:
    st.info("Chưa có lệnh sản xuất để theo dõi.")
else:
    target_lsx = st.selectbox("Chọn lệnh cần theo dõi / xử lý sự cố", lsx_df["ma_lsx"].tolist(), key="ctrl_lsx")
    cur_status = lsx_df.loc[lsx_df["ma_lsx"] == target_lsx, "trang_thai"].values[0]

    wip_states = {"Đang sản xuất", "Hoàn thành"}
    next_states = sorted(s for s in P.TRANSITIONS.get(cur_status, set()) if s not in wip_states)

    st.write(f"Trạng thái hiện tại của **{target_lsx}**: `{cur_status}`")
    if next_states:
        s1, s2, s3 = st.columns([1.5, 2.5, 1.2])
        with s1:
            new_state = st.selectbox("Chuyển sang trạng thái", next_states)
        with s2:
            note_txt = st.text_input("Ghi chú / Lý do chuyển trạng thái", placeholder="VD: Tạm dừng kiểm tra đồ gá trạm T2...")
        with s3:
            st.write("")
            st.write("")
            if st.button("Cập nhật trạng thái", width="stretch"):
                if show_error(P.change_status, target_lsx, new_state, None, note_txt) is not None:
                    st.success(f"Đã chuyển {target_lsx} sang '{new_state}'")
                    st.rerun()
    else:
        st.caption("Không có thao tác điều độ bổ sung cho trạng thái hiện tại (các bước chạy máy thực hiện tại trang M3 Thực thi WIP).")

    hist_df = query_df(
        """SELECT *
           FROM lich_su_trang_thai
           WHERE ma_lsx = ?
           ORDER BY id""",
        (target_lsx,),
    )
    st.markdown("**Lịch sử chuyển trạng thái của lệnh**")
    st.dataframe(hist_df, width="stretch", hide_index=True)
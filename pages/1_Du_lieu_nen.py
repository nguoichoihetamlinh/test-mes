import pandas as pd
import streamlit as st

from db import database as db
from services import master_data as M
from ui import require_role, show_error

st.set_page_config(page_title="Dữ liệu nền", layout="wide")
require_role("Quản trị hệ thống")
st.title("M1 Dữ liệu nền")


def get_required_columns(table_name: str) -> set[str]:
    """Tự động lấy tất cả cột khóa chính (pk) và cột bắt buộc (notnull) từ SQLite."""
    info = db.query_df(f"PRAGMA table_info({table_name})")
    if info.empty:
        return set()
    req = info[(info["pk"] > 0) | (info["notnull"] == 1)]
    # Loại trừ cột tự tăng INTEGER PRIMARY KEY nếu có
    auto_inc = info[(info["pk"] > 0) & (info["type"].str.upper() == "INTEGER")]
    return set(req["name"]) - set(auto_inc["name"])


table = st.selectbox("Bảng dữ liệu", db.MASTER_TABLES)
df = db.list_rows(table)
st.dataframe(df, width="stretch", hide_index=True)

required_cols = get_required_columns(table)

with st.expander("Thêm một dòng"):
    with st.form("them"):
        values = {
            c: st.text_input(f"{c} :red[*]" if c in required_cols else c)
            for c in df.columns
        }
        st.caption(":red[*] Trường thông tin bắt buộc nhập")
        if st.form_submit_button("Lưu"):
            data = {k: (v.strip() if v.strip() != "" else None) for k, v in values.items()}
            missing = [c for c in df.columns if c in required_cols and data.get(c) is None]
            if missing:
                st.error(f"Vui lòng nhập đầy đủ các trường bắt buộc (*): {', '.join(missing)}")
            elif show_error(db.insert_row, table, data) is not None:
                st.success("Đã thêm")
                st.rerun()

with st.expander("Xóa một dòng"):
    key_col = df.columns[0]
    key = st.selectbox(f"Chọn {key_col}", df[key_col].astype(str).tolist() if not df.empty else [])
    if st.button("Xóa") and key:
        show_error(db.delete_row, table, key_col, key)
        st.rerun()

with st.expander("Sửa một dòng"):
    if df.empty:
        st.info("Bảng hiện chưa có dữ liệu để sửa.")
    else:
        key_col = df.columns[0]
        key = st.selectbox(
            f"Chọn {key_col} cần sửa",
            df[key_col].astype(str).tolist(),
            key="edit_key_select",
        )
        old_row = df[df[key_col].astype(str) == key].iloc[0]

        with st.form(f"sua_{table}_{key}"):
            edit_values = {}
            for c in df.columns:
                raw_val = old_row[c]
                old_str = "" if pd.isna(raw_val) else str(raw_val)
                label = f"{c} :red[*]" if c in required_cols else c

                if c == key_col:
                    st.text_input(label, value=old_str, disabled=True)
                else:
                    edit_values[c] = st.text_input(label, value=old_str)
            st.caption(":red[*] Trường thông tin bắt buộc nhập")

            if st.form_submit_button("Lưu"):
                data = {k: (v.strip() if v.strip() != "" else None) for k, v in edit_values.items()}
                missing = [c for c in edit_values if c in required_cols and data.get(c) is None]
                if missing:
                    st.error(f"Vui lòng nhập đầy đủ các trường bắt buộc (*): {', '.join(missing)}")
                elif show_error(db.update_row, table, key_col, key, data) is not None:
                    st.success("Đã cập nhật")
                    st.rerun()

st.subheader("Kiểm tra dữ liệu nền")
# TODO Buổi 2: viết M.validate_master_data và M.get_stock trong services/master_data.py
try:
    issues = M.validate_master_data()
except NotImplementedError:
    st.info("Chưa viết validate_master_data (Buổi 2)")
    st.stop()
if issues.empty:
    st.success("Không phát hiện vấn đề")
else:
    st.dataframe(issues, width="stretch", hide_index=True)

st.subheader("Tồn kho vật tư")
st.dataframe(M.get_stock(), width="stretch", hide_index=True)
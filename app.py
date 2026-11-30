"""
CAM True-Up — Streamlit app
=============================
Two steps:

  1. Generate Review Queue — upload the raw Yardi GL export for the period,
     and optionally a Nexus AP detail export. The engine auto-confirms
     multi-building splits that already tie to the property's pro-rata
     schedule, and surfaces only the genuine exceptions (mismatched splits,
     reclass/reversal-keyword hits, and — if a Nexus file was supplied —
     invoices where the AP coding doesn't match what landed in the GL) in a
     downloadable review-queue workbook.

  2. Generate Final Workbook — upload that same GL export again, plus the
     review queue after you've filled in the Action column. Produces the
     Consolidated / Summary / Summary (Adjusted) / Building Summary workbook.
"""

import os
import sys
import tempfile

import streamlit as st

sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'pipeline'))

from property_config import discover_properties, PropertyConfig  # noqa: E402
from parsers.yardi_gl import parse_gl  # noqa: E402
from parsers.nexus_ap_detail import parse_nexus_detail  # noqa: E402
from cam_true_up_engine import run_detection  # noqa: E402
from nexus_gl_reconciler import reconcile as reconcile_nexus, detect_split_anomalies  # noqa: E402
from review_queue_builder import generate_review_queue  # noqa: E402
from workbook_generator import (  # noqa: E402
    load_reallocation_dispositions, load_keyword_dispositions,
    build_adjustment_lines, index_transactions_by_control_ref,
    generate_true_up_workbook,
)

_DATA_DIR = os.path.join(os.path.dirname(__file__), 'data')


def _save_upload(uploaded_file) -> str:
    suffix = os.path.splitext(uploaded_file.name)[1] or '.xlsx'
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    tmp.write(uploaded_file.getbuffer())
    tmp.close()
    return tmp.name


def _property_picker(key: str):
    props = discover_properties(_DATA_DIR)
    if not props:
        st.error(f"No property configs found under {_DATA_DIR}. "
                 f"Add a data/{{property_code}}/config.yaml.")
        return None
    labels = [p['display_name'] for p in props]
    idx = st.selectbox("Property", options=range(len(props)),
                        format_func=lambda i: labels[i], key=key)
    return props[idx]['cfg']


st.set_page_config(page_title="CAM True-Up", layout="wide")
st.title("CAM True-Up")
st.caption(
    "Auto-confirms multi-building GL splits that already tie to the pro-rata "
    "schedule, and shrinks the true-up review down to the lines that actually "
    "need a judgment call."
)

tab1, tab2, tab3 = st.tabs(["1. Generate Review Queue", "2. Generate Final Workbook", "3. Tenant reconciliation"])
# ── Tab 1: Generate Review Queue ──────────────────────────────────────────────
with tab1:
    cfg1 = _property_picker("prop1")

    gl_file = st.file_uploader(
        "Raw Yardi GL export (.xlsx)", type=["xlsx"], key="gl_upload_1",
        help="The full-year GL Detail export from Yardi (multi-building combined format).",
    )
    sheet_name = st.text_input(
        "Sheet name (leave blank to use the active/first sheet)", value="", key="sheet1",
    )
    nexus_file = st.file_uploader(
        "Nexus AP detail export (.csv) — optional", type=["csv"], key="nexus_upload_1",
        help="Invoice-line detail from Nexus (Vendor, Line Item Property Name, GL Code, "
             "Invoice Number, Invoice Total, Line Amount, ...). If supplied, cross-checks "
             "AP coding intent against what actually posted to the GL.",
    )
    period_label = st.text_input("Period label (for the workbook header)", value="", key="period1")

    if gl_file and cfg1 and st.button("Run detection", type="primary"):
        with st.spinner("Parsing GL and running detection..."):
            gl_path = _save_upload(gl_file)
            try:
                parsed = parse_gl(gl_path, sheet_name=sheet_name.strip() or None)
                det = run_detection(parsed.all_transactions, cfg1)

                nexus_findings, nexus_stats, split_anomalies = None, None, None
                if nexus_file:
                    nexus_path = _save_upload(nexus_file)
                    try:
                        nexus_lines = parse_nexus_detail(nexus_path)
                        nexus_findings, nexus_stats = reconcile_nexus(nexus_lines, parsed.all_transactions, cfg1)
                        split_anomalies = detect_split_anomalies(nexus_lines, cfg1)
                    finally:
                        os.unlink(nexus_path)
            finally:
                os.unlink(gl_path)

        st.session_state["det"] = det
        st.session_state["cfg1"] = cfg1
        st.session_state["gl_filename"] = gl_file.name
        st.session_state["period_label"] = period_label or parsed.metadata.period
        st.session_state["nexus_findings"] = nexus_findings
        st.session_state["nexus_stats"] = nexus_stats
        st.session_state["split_anomalies"] = split_anomalies

    det = st.session_state.get("det")
    if det:
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Raw transactions", f"{det.total_transaction_count:,}")
        total_groups = len(det.reallocation_candidates) + det.reallocation_confirmed_count
        auto_pct = det.reallocation_confirmed_count / total_groups if total_groups else 0
        c2.metric("Multi-building groups auto-confirmed", f"{det.reallocation_confirmed_count:,}",
                  help=f"{auto_pct:.0%} of {total_groups:,} multi-building groups tie to the pro-rata schedule.")
        c3.metric("Reallocation exceptions", f"{len(det.reallocation_candidates):,}")
        c4.metric("Keyword flags", f"{len(det.keyword_flags):,}")

        st.info(f"Review queue: **{det.review_item_count:,} lines** need your input "
                f"(down from {det.total_transaction_count:,} raw transactions).")

        nexus_findings = st.session_state.get("nexus_findings")
        nexus_stats = st.session_state.get("nexus_stats")
        split_anomalies = st.session_state.get("split_anomalies")
        if nexus_findings is not None:
            nc1, nc2 = st.columns(2)
            nc1.metric("Nexus vs GL findings", f"{len(nexus_findings):,}",
                       help=f"Checked {nexus_stats.get('nexus_invoices', 0):,} Nexus invoices against the GL. "
                            f"{nexus_stats.get('incomplete_extract_invoice_count', 0)} invoices excluded "
                            f"(incomplete Nexus extract, not a GL issue).")
            nc2.metric("Nexus split anomalies", f"{len(split_anomalies):,}",
                       help="Invoices coded to fewer buildings than that vendor/account is normally split "
                            "across — e.g. a shared payroll invoice landing 100% on one building.")

        with tempfile.NamedTemporaryFile(delete=False, suffix='.xlsx') as tmp_out:
            generate_review_queue(
                det, st.session_state["cfg1"], st.session_state["gl_filename"],
                st.session_state["period_label"], tmp_out.name,
                nexus_findings=nexus_findings, nexus_stats=nexus_stats,
                split_anomalies=split_anomalies,
            )
            with open(tmp_out.name, 'rb') as f:
                data = f.read()
        os.unlink(tmp_out.name)

        st.download_button(
            "Download Review Queue workbook", data=data,
            file_name=f"{st.session_state['cfg1'].file_prefix}_Review_Queue.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        st.caption(
            "Open the Review Queue, fill in the yellow **Action** column on the "
            "'Reallocation Exceptions' and 'Keyword Flags' tabs, save it, then move to Step 2."
        )

# ── Tab 2: Generate Final Workbook ────────────────────────────────────────────
with tab2:
    cfg2 = _property_picker("prop2")

    gl_file2 = st.file_uploader(
        "Same raw Yardi GL export (.xlsx)", type=["xlsx"], key="gl_upload_2",
    )
    sheet_name2 = st.text_input(
        "Sheet name (leave blank to use the active/first sheet)", value="", key="sheet2",
    )
    rq_file = st.file_uploader(
        "Completed Review Queue workbook (.xlsx)", type=["xlsx"], key="rq_upload",
        help="The Review Queue from Step 1, with the Action columns filled in.",
    )

    if gl_file2 and rq_file and cfg2 and st.button("Generate final workbook", type="primary"):
        with st.spinner("Applying dispositions and building the workbook..."):
            gl_path = _save_upload(gl_file2)
            rq_path = _save_upload(rq_file)
            try:
                parsed = parse_gl(gl_path, sheet_name=sheet_name2.strip() or None)
                excluded = set(cfg2.excluded_property_codes)
                in_scope = [
                    t for t in parsed.all_transactions
                    if (t.entity or '').strip().lower() not in excluded
                ]

                realloc_disp = load_reallocation_dispositions(rq_path, cfg2)
                kw_disp = load_keyword_dispositions(rq_path)
                idx = index_transactions_by_control_ref(parsed.all_transactions)
                adjustments = build_adjustment_lines(realloc_disp, kw_disp, idx, cfg2)

                out_tmp = tempfile.NamedTemporaryFile(delete=False, suffix='.xlsx')
                out_tmp.close()
                generate_true_up_workbook(in_scope, adjustments, cfg2, out_tmp.name)
                with open(out_tmp.name, 'rb') as f:
                    final_bytes = f.read()
                os.unlink(out_tmp.name)
            finally:
                os.unlink(gl_path)
                os.unlink(rq_path)

        st.success(f"Generated {len(adjustments)} true-up adjustment lines from your dispositions "
                   f"({len(realloc_disp)} reallocation + {len(kw_disp)} reclass decisions).")
        st.download_button(
            "Download Final Workbook", data=final_bytes,
            file_name=f"{cfg2.file_prefix}_True_Up_Final.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        st.caption(
            "Contains Consolidated (GL + adjustment lines), Summary (As-Coded), "
            "Summary (Adjusted), and Building Summary tabs — all formula-driven, "
            "so it recalculates if you edit an Action and regenerate."
        )

# ── Tab 3: per-tenant reconciliation from the lease records (views/tenant_recon.py) ──
with tab3:
    from views.tenant_recon import render as _render_tenant_recon  # noqa: E402
    _render_tenant_recon()

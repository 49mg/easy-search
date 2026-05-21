import time
import io
import csv
import json
import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse

import streamlit as st
from ddgs import DDGS
from ddgs.exceptions import DDGSException

# ── page config ────────────────────────────────────────────────────────────────
st.set_page_config(
    page_title="Easy Search",
    page_icon="🔍",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown("""
<style>
    /* hide the default Streamlit header so it no longer overlaps the tab row */
    header[data-testid="stHeader"] { display: none !important; }
    /* pull content up to use the freed space */
    .block-container { padding-top: 2rem; padding-bottom: 2rem; }
    /* give the sidebar a bit of breathing room at the top too */
    section[data-testid="stSidebar"] > div:first-child { padding-top: 1.5rem; }
    div[data-testid="stExpander"] { border: 1px solid #2d2d3e; border-radius: 8px; }
</style>
""", unsafe_allow_html=True)

# ── operator registry ──────────────────────────────────────────────────────────
OPERATORS: dict[str, dict] = {
    "keyword": {
        "label": "Keyword", "icon": "🔍", "color": "#4A90D9",
        "has_value": True, "placeholder": "your search term", "template": "{value}",
        "description": "A plain keyword or search term.", "example": "python tutorial",
        "tip": "Use multiple keyword blocks to combine terms.",
    },
    "site": {
        "label": "site:", "icon": "🌐", "color": "#27AE60",
        "has_value": True, "placeholder": "example.com", "template": "site:{value}",
        "description": "Restrict results to a specific website or domain.",
        "example": "site:github.com", "tip": "You can use a subdomain like site:docs.python.org.",
    },
    "exact": {
        "label": '"Exact phrase"', "icon": "💬", "color": "#8E44AD",
        "has_value": True, "placeholder": "exact phrase here", "template": '"{value}"',
        "description": "Words must appear together in this exact order.",
        "example": '"open source software"', "tip": "Wrap multi-word terms to avoid splitting them.",
    },
    "exclude": {
        "label": "-Exclude", "icon": "🚫", "color": "#E74C3C",
        "has_value": True, "placeholder": "word to exclude", "template": "-{value}",
        "description": "Remove results that contain this word.",
        "example": "-spam", "tip": 'Combine with exact phrase: -"social media".',
    },
    "include": {
        "label": "+Include", "icon": "✅", "color": "#16A085",
        "has_value": True, "placeholder": "word to force-include", "template": "+{value}",
        "description": "Force a word to appear (overrides stop-word filtering).",
        "example": "+free", "tip": "Useful for common words engines normally skip.",
    },
    "filetype": {
        "label": "filetype:", "icon": "📄", "color": "#D35400",
        "has_value": True, "placeholder": "pdf", "template": "filetype:{value}",
        "description": "Limit results to a specific file type.",
        "example": "filetype:pdf", "tip": "Common types: pdf, doc, xls, ppt, csv, txt.",
    },
    "intitle": {
        "label": "intitle:", "icon": "🔤", "color": "#2980B9",
        "has_value": True, "placeholder": "word in page title", "template": "intitle:{value}",
        "description": "Match pages that have this word in their HTML title.",
        "example": "intitle:login", "tip": "Use allintitle: to require multiple words in the title.",
    },
    "inurl": {
        "label": "inurl:", "icon": "🔗", "color": "#F39C12",
        "has_value": True, "placeholder": "word in URL", "template": "inurl:{value}",
        "description": "Match pages that have this word somewhere in their URL.",
        "example": "inurl:admin", "tip": "Use allinurl: to require multiple words in the URL.",
    },
    "related": {
        "label": "related:", "icon": "🔄", "color": "#1ABC9C",
        "has_value": True, "placeholder": "example.com", "template": "related:{value}",
        "description": "Find websites similar to the given domain.",
        "example": "related:nytimes.com", "tip": "Works best with major well-known domains.",
    },
    "OR": {
        "label": "OR", "icon": "⚡", "color": "#7F8C8D",
        "has_value": False, "placeholder": None, "template": "OR",
        "description": "Logical OR — match at least one of the surrounding terms.",
        "example": "cat OR dog", "tip": "Must be uppercase. Place between two terms.",
    },
    "wildcard": {
        "label": "* Wildcard", "icon": "🌟", "color": "#95A5A6",
        "has_value": False, "placeholder": None, "template": "*",
        "description": "Wildcard that stands in for any single word inside a phrase.",
        "example": '"how to * python"', "tip": "Only works inside quoted phrases.",
    },
}

# ── query templates ────────────────────────────────────────────────────────────
TEMPLATES: dict[str, list] = {
    "📊 Find Dataset": [
        {"type": "keyword", "value": ""},
        {"type": "site", "value": "kaggle.com"},
        {"type": "OR", "value": ""},
        {"type": "site", "value": "huggingface.co"},
        {"type": "OR", "value": ""},
        {"type": "site", "value": "data.gov"},
    ],
    "📄 Find Research Paper": [
        {"type": "keyword", "value": ""},
        {"type": "site", "value": "arxiv.org"},
        {"type": "OR", "value": ""},
        {"type": "site", "value": "paperswithcode.com"},
    ],
    "💻 Find GitHub Repo": [
        {"type": "keyword", "value": ""},
        {"type": "site", "value": "github.com"},
    ],
    "📁 Find CSV / Excel File": [
        {"type": "keyword", "value": ""},
        {"type": "filetype", "value": "csv"},
        {"type": "OR", "value": ""},
        {"type": "filetype", "value": "xlsx"},
    ],
    "📖 Find API Docs": [
        {"type": "keyword", "value": ""},
        {"type": "intitle", "value": "API"},
        {"type": "OR", "value": ""},
        {"type": "intitle", "value": "documentation"},
    ],
    "🎓 Find Tutorial": [
        {"type": "keyword", "value": ""},
        {"type": "intitle", "value": "tutorial"},
        {"type": "exclude", "value": "paid"},
    ],
}

# ── batch search sites ─────────────────────────────────────────────────────────
BATCH_SITES: dict[str, str] = {
    "🤗 Hugging Face": "huggingface.co",
    "📊 Kaggle": "kaggle.com",
    "📄 Papers With Code": "paperswithcode.com",
    "🔬 arXiv": "arxiv.org",
    "💻 GitHub": "github.com",
    "🏛️ data.gov": "data.gov",
    "🌐 UCI ML Repo": "archive.ics.uci.edu",
    "🔷 Stack Overflow": "stackoverflow.com",
    "📰 Medium": "medium.com",
    "📝 Towards Data Science": "towardsdatascience.com",
}

REGIONS: dict[str, str] = {
    "🌍 Worldwide": "wt-wt",
    "🇺🇸 USA": "us-en",
    "🇬🇧 UK": "uk-en",
    "🇩🇪 Germany": "de-de",
    "🇫🇷 France": "fr-fr",
    "🇯🇵 Japan": "jp-ja",
    "🇧🇷 Brazil": "br-pt",
    "🇮🇳 India": "in-en",
    "🇦🇺 Australia": "au-en",
    "🇨🇦 Canada": "ca-en",
}

DATE_LIMITS: dict[str, str | None] = {
    "Any time": None,
    "Past day": "d",
    "Past week": "w",
    "Past month": "m",
    "Past year": "y",
}

# ── helpers ────────────────────────────────────────────────────────────────────

def build_query(blocks: list[dict]) -> str:
    parts = []
    for b in blocks:
        op = OPERATORS[b["type"]]
        val = b.get("value", "").strip()
        if op["has_value"]:
            if val:
                parts.append(op["template"].format(value=val))
        else:
            parts.append(op["template"])
    return " ".join(parts)


def fetch_results(
    query: str,
    max_results: int = 10,
    timelimit: str | None = None,
    region: str = "wt-wt",
    retries: int = 3,
    delay: int = 2,
) -> list[dict] | None:
    with DDGS() as ddgs:
        for attempt in range(retries):
            try:
                results = ddgs.text(
                    query,
                    max_results=max_results,
                    timelimit=timelimit,
                    region=region,
                )
                if results:
                    return results
            except DDGSException:
                pass
            if attempt < retries - 1:
                time.sleep(delay)
    return None


def deduplicate(results: list[dict]) -> list[dict]:
    seen: set[str] = set()
    out = []
    for r in results:
        url = r.get("href", "")
        if url not in seen:
            seen.add(url)
            out.append(r)
    return out


def get_domain(url: str) -> str:
    try:
        return urlparse(url).netloc.replace("www.", "")
    except Exception:
        return ""


def to_csv_bytes(results: list[dict]) -> bytes:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=["title", "url", "snippet"])
    writer.writeheader()
    for r in results:
        writer.writerow({"title": r.get("title", ""), "url": r.get("href", ""), "snippet": r.get("body", "")})
    return buf.getvalue().encode("utf-8")


def to_json_bytes(results: list[dict]) -> bytes:
    data = [{"title": r.get("title", ""), "url": r.get("href", ""), "snippet": r.get("body", "")} for r in results]
    return json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")


def next_id() -> int:
    st.session_state._counter = st.session_state.get("_counter", 0) + 1
    return st.session_state._counter


def blocks_from_template(template_key: str) -> list[dict]:
    return [{"id": next_id(), "type": b["type"], "value": b["value"]} for b in TEMPLATES[template_key]]


def push_history(query: str, results_count: int, blocks: list[dict]) -> None:
    entry = {
        "query": query,
        "timestamp": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "results_count": results_count,
        "blocks": [{"type": b["type"], "value": b.get("value", "")} for b in blocks],
    }
    st.session_state.history.insert(0, entry)
    st.session_state.history = st.session_state.history[:50]


# ── session state init ─────────────────────────────────────────────────────────
_DEFAULTS: dict = {
    "blocks": [],
    "results": None,
    "last_query": "",
    "history": [],
    "saved_queries": [],
    "compare_blocks_l": [],
    "compare_blocks_r": [],
    "compare_results_l": None,
    "compare_results_r": None,
    "compare_query_l": "",
    "compare_query_r": "",
    "batch_results": {},
    "timelimit": None,
    "region": "wt-wt",
    "dedup": False,
}
for _k, _v in _DEFAULTS.items():
    if _k not in st.session_state:
        st.session_state[_k] = _v

# ── reusable: render result cards ──────────────────────────────────────────────

def render_result_cards(results: list[dict], query: str = "", prefix: str = "main") -> None:
    if not results:
        st.error("No results found. Try adjusting your query.")
        return

    displayed = deduplicate(results) if st.session_state.dedup else list(results)

    # domain filter
    domain_filter = st.text_input(
        "Filter by domain",
        placeholder="e.g. github.com",
        key=f"{prefix}_domain_filter",
        label_visibility="collapsed",
    )
    col_filter, col_csv, col_json = st.columns([4, 1, 1])
    with col_filter:
        st.caption(f"{'🔎 Filter by domain:' if not domain_filter else f'Showing results from: {domain_filter}'}")
    with col_csv:
        st.download_button(
            "⬇️ CSV",
            data=to_csv_bytes(displayed),
            file_name="results.csv",
            mime="text/csv",
            use_container_width=True,
            key=f"{prefix}_dl_csv",
        )
    with col_json:
        st.download_button(
            "⬇️ JSON",
            data=to_json_bytes(displayed),
            file_name="results.json",
            mime="application/json",
            use_container_width=True,
            key=f"{prefix}_dl_json",
        )

    if domain_filter:
        displayed = [r for r in displayed if domain_filter.lower() in get_domain(r.get("href", "")).lower()]

    st.caption(f"{len(displayed)} result(s)" + (f"  ·  Query: `{query}`" if query else ""))

    for i, r in enumerate(displayed, 1):
        title = r.get("title", "(no title)")
        href = r.get("href", "")
        body = r.get("body", "")
        domain = get_domain(href)
        st.markdown(
            f"""<div style="border:1px solid #2d2d3e;border-radius:10px;padding:12px 16px;
            margin-bottom:8px;background:#1a1a2e">
            <div style="font-size:0.75rem;color:#888;margin-bottom:2px">#{i} · {domain}</div>
            <div style="font-size:1rem;font-weight:700;margin-bottom:3px">
                <a href="{href}" target="_blank" style="color:#4A90D9;text-decoration:none">{title}</a>
            </div>
            <div style="font-size:0.75rem;color:#27AE60;margin-bottom:6px">{href}</div>
            <div style="font-size:0.85rem;color:#ccc;line-height:1.5">{body}</div>
            </div>""",
            unsafe_allow_html=True,
        )


# ── reusable: render query builder ────────────────────────────────────────────

def render_query_builder(prefix: str, blocks_key: str) -> str:
    """Renders reorder + edit + preview. Returns the built query string."""
    blocks = st.session_state[blocks_key]

    if not blocks:
        st.info("Add operators using the **sidebar** (or template buttons above).")
        return ""

    # reorder
    st.markdown("##### 🔀 Reorder")
    move_up = None
    move_down = None
    n = len(blocks)
    hdr = st.columns([6, 1, 1])
    hdr[1].markdown("<div style='text-align:center;font-size:0.7rem;color:#666'>up</div>", unsafe_allow_html=True)
    hdr[2].markdown("<div style='text-align:center;font-size:0.7rem;color:#666'>down</div>", unsafe_allow_html=True)

    for idx, block in enumerate(blocks):
        op = OPERATORS[block["type"]]
        op_color = op["color"]
        op_icon = op["icon"]
        op_label = op["label"]
        bval = block.get("value", "")
        val_span = f"  <span style='color:#aaa;font-size:0.8rem'>· {bval}</span>" if bval else ""
        row = st.columns([6, 1, 1])
        with row[0]:
            st.markdown(
                f"<div style='padding:5px 10px;border-left:3px solid {op_color};"
                f"border-radius:4px;background:#1e1e2e;margin:2px 0'>"
                f"{op_icon} <span style='color:{op_color};font-weight:700'>{op_label}</span>"
                f"{val_span}</div>",
                unsafe_allow_html=True,
            )
        with row[1]:
            if idx > 0 and st.button("↑", key=f"{prefix}_up_{block['id']}", use_container_width=True):
                move_up = idx
        with row[2]:
            if idx < n - 1 and st.button("↓", key=f"{prefix}_dn_{block['id']}", use_container_width=True):
                move_down = idx

    if move_up is not None:
        b = st.session_state[blocks_key]
        b[move_up - 1], b[move_up] = b[move_up], b[move_up - 1]
        st.rerun()
    if move_down is not None:
        b = st.session_state[blocks_key]
        b[move_down], b[move_down + 1] = b[move_down + 1], b[move_down]
        st.rerun()

    st.divider()

    # edit values
    st.markdown("##### ✏️ Edit Values")
    to_delete = None
    cols_per_row = 3
    for row_start in range(0, len(blocks), cols_per_row):
        row_blocks = blocks[row_start: row_start + cols_per_row]
        cols = st.columns(cols_per_row)
        for col, block in zip(cols, row_blocks):
            op = OPERATORS[block["type"]]
            op_color = op["color"]
            op_icon = op["icon"]
            op_label = op["label"]
            with col:
                st.markdown(
                    f"<div style='border-left:4px solid {op_color};background:#1e1e2e;"
                    f"border-radius:8px;padding:8px 12px 4px 12px;margin-bottom:4px'>"
                    f"<span style='font-size:1.1rem'>{op_icon}</span> "
                    f"<span style='font-weight:700;color:{op_color}'>{op_label}</span></div>",
                    unsafe_allow_html=True,
                )
                if op["has_value"]:
                    new_val = st.text_input(
                        "val",
                        value=block["value"],
                        placeholder=op["placeholder"],
                        key=f"{prefix}_val_{block['id']}",
                        label_visibility="collapsed",
                    )
                    block["value"] = new_val
                else:
                    tmpl = op["template"]
                    st.markdown(
                        f"<div style='color:#888;font-size:0.8rem;padding:4px 0 6px 2px'>"
                        f"Inserts <code>{tmpl}</code></div>",
                        unsafe_allow_html=True,
                    )
                if st.button("🗑️ Remove", key=f"{prefix}_del_{block['id']}", use_container_width=True):
                    to_delete = block["id"]

    if to_delete is not None:
        st.session_state[blocks_key] = [b for b in st.session_state[blocks_key] if b["id"] != to_delete]
        st.rerun()

    # query preview
    st.divider()
    query = build_query(st.session_state[blocks_key])
    st.markdown("##### 👁️ Query Preview")
    if query:
        st.code(query, language=None)
    else:
        st.warning("Query is empty — fill in at least one value.")
    return query


# ═══════════════════════════════════════════════════════════════════════════════
# SIDEBAR
# ═══════════════════════════════════════════════════════════════════════════════
with st.sidebar:
    st.markdown("## 🔍 Easy Search")
    st.caption("Build powerful DuckDuckGo queries by combining operators.")
    st.divider()

    # ── add operators (open by default) ───────────────────────────────────────
    with st.expander("➕ Add Operators", expanded=True):
        st.caption("Click **Add** to place an operator in the Builder tab.")
        for op_key, op in OPERATORS.items():
            c_lbl, c_btn = st.columns([4, 1])
            with c_lbl:
                op_icon = op["icon"]
                op_label = op["label"]
                op_desc = op["description"]
                st.markdown(f"**{op_icon} {op_label}**")
                st.caption(op_desc)
            with c_btn:
                if st.button("Add", key=f"add_{op_key}", use_container_width=True):
                    st.session_state.blocks.append({"id": next_id(), "type": op_key, "value": ""})
                    st.rerun()

    # ── templates ─────────────────────────────────────────────────────────────
    with st.expander("🎯 Query Templates", expanded=False):
        st.caption("Load a pre-built operator stack, then fill in your keyword.")
        for tname in TEMPLATES:
            if st.button(tname, key=f"tpl_{tname}", use_container_width=True):
                st.session_state.blocks = blocks_from_template(tname)
                st.rerun()

    # ── search filters ─────────────────────────────────────────────────────────
    with st.expander("⚙️ Search Filters", expanded=False):
        date_label = st.selectbox("Date range", list(DATE_LIMITS.keys()), key="date_select")
        st.session_state.timelimit = DATE_LIMITS[date_label]

        region_label = st.selectbox("Region", list(REGIONS.keys()), key="region_select")
        st.session_state.region = REGIONS[region_label]

        st.session_state.dedup = st.toggle("Deduplicate results", value=st.session_state.dedup)

    # ── saved queries ──────────────────────────────────────────────────────────
    with st.expander("💾 Saved Queries", expanded=False):
        save_name = st.text_input("Name", placeholder="My query name", key="save_name_input")
        if st.button("💾 Save current query", use_container_width=True, disabled=not st.session_state.blocks):
            if save_name.strip():
                st.session_state.saved_queries.append({
                    "name": save_name.strip(),
                    "saved_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
                    "blocks": [{"type": b["type"], "value": b.get("value", "")} for b in st.session_state.blocks],
                })
                st.success(f"Saved: {save_name.strip()}")
            else:
                st.warning("Enter a name first.")

        if st.session_state.saved_queries:
            st.markdown("**Saved:**")
            to_delete_saved = None
            for si, sq in enumerate(st.session_state.saved_queries):
                sc1, sc2, sc3 = st.columns([4, 2, 1])
                with sc1:
                    st.markdown(f"**{sq['name']}**")
                    st.caption(sq["saved_at"])
                with sc2:
                    if st.button("Load", key=f"sq_load_{si}", use_container_width=True):
                        st.session_state.blocks = [
                            {"id": next_id(), "type": b["type"], "value": b["value"]}
                            for b in sq["blocks"]
                        ]
                        st.rerun()
                with sc3:
                    if st.button("🗑️", key=f"sq_del_{si}", use_container_width=True):
                        to_delete_saved = si
            if to_delete_saved is not None:
                st.session_state.saved_queries.pop(to_delete_saved)
                st.rerun()
        else:
            st.caption("No saved queries yet.")

    # ── operator reference ─────────────────────────────────────────────────────
    with st.expander("📖 Operator Reference", expanded=False):
        for op_key, op in OPERATORS.items():
            op_icon = op["icon"]
            op_label = op["label"]
            op_desc = op["description"]
            op_example = op["example"]
            op_tip = op["tip"]
            with st.expander(f"{op_icon} {op_label}"):
                st.markdown(f"**Description:** {op_desc}")
                st.code(op_example, language=None)
                st.info(f"💡 {op_tip}")


# ═══════════════════════════════════════════════════════════════════════════════
# MAIN TABS
# ═══════════════════════════════════════════════════════════════════════════════
tab_builder, tab_compare, tab_batch, tab_history = st.tabs([
    "🛠️ Builder", "⚖️ Compare", "🌐 Batch Search", "📚 History"
])

# ══════════════════════════════════════════════════
# TAB 1 — BUILDER
# ══════════════════════════════════════════════════
with tab_builder:
    st.markdown("## 🛠️ Query Builder")
    st.caption("Add operators from the sidebar, arrange and edit them below, then search.")

    query = render_query_builder("main", "blocks")

    if query:
        st.divider()
        c_slider, c_search, c_clear = st.columns([3, 2, 1])
        with c_slider:
            max_results = st.slider("Max results", 1, 30, 10, key="main_max")
        with c_search:
            if st.button("🔍 Search", use_container_width=True, type="primary", key="main_search"):
                st.session_state.last_query = query
                with st.spinner("Searching DuckDuckGo…"):
                    st.session_state.results = fetch_results(
                        query,
                        max_results=max_results,
                        timelimit=st.session_state.timelimit,
                        region=st.session_state.region,
                    )
                if st.session_state.results is not None:
                    push_history(query, len(st.session_state.results or []), st.session_state.blocks)
        with c_clear:
            if st.button("🗑️ Clear", use_container_width=True, key="main_clear"):
                st.session_state.blocks = []
                st.session_state.results = None
                st.session_state.last_query = ""
                st.rerun()

    if st.session_state.results is not None:
        st.divider()
        st.markdown("## 📋 Search Results")
        render_result_cards(st.session_state.results, st.session_state.last_query, "main")


# ══════════════════════════════════════════════════
# TAB 2 — COMPARE
# ══════════════════════════════════════════════════
with tab_compare:
    st.markdown("## ⚖️ Side-by-Side Compare")
    st.caption("Build two independent queries and compare their results in parallel.")

    col_l, col_sep, col_r = st.columns([10, 1, 10])

    with col_l:
        st.markdown("### Query A")
        # template + add operator for left side
        with st.expander("➕ Add operator / template", expanded=False):
            tpl_l = st.selectbox("Template", ["— none —"] + list(TEMPLATES.keys()), key="cmp_tpl_l")
            if st.button("Load template →", key="cmp_tpl_load_l", use_container_width=True) and tpl_l != "— none —":
                st.session_state.compare_blocks_l = blocks_from_template(tpl_l)
                st.rerun()
            st.markdown("**Or add single operator:**")
            op_choice_l = st.selectbox("Operator", list(OPERATORS.keys()), key="cmp_op_l",
                                       format_func=lambda k: f"{OPERATORS[k]['icon']} {OPERATORS[k]['label']}")
            if st.button("Add operator →", key="cmp_add_l", use_container_width=True):
                st.session_state.compare_blocks_l.append({"id": next_id(), "type": op_choice_l, "value": ""})
                st.rerun()

        query_l = render_query_builder("cmp_l", "compare_blocks_l")

        if query_l:
            c_max_l, c_btn_l = st.columns([2, 1])
            with c_max_l:
                max_l = st.slider("Max results", 1, 30, 10, key="cmp_max_l")
            with c_btn_l:
                if st.button("🔍 Search A", use_container_width=True, type="primary", key="cmp_search_l"):
                    st.session_state.compare_query_l = query_l
                    with st.spinner("Searching…"):
                        st.session_state.compare_results_l = fetch_results(
                            query_l, max_results=max_l,
                            timelimit=st.session_state.timelimit,
                            region=st.session_state.region,
                        )

        if st.session_state.compare_results_l is not None:
            st.divider()
            st.markdown("#### Results A")
            render_result_cards(st.session_state.compare_results_l, st.session_state.compare_query_l, "cmp_l")

    with col_sep:
        st.markdown("<div style='border-left:1px solid #2d2d3e;height:100%;margin:auto'></div>",
                    unsafe_allow_html=True)

    with col_r:
        st.markdown("### Query B")
        with st.expander("➕ Add operator / template", expanded=False):
            tpl_r = st.selectbox("Template", ["— none —"] + list(TEMPLATES.keys()), key="cmp_tpl_r")
            if st.button("Load template →", key="cmp_tpl_load_r", use_container_width=True) and tpl_r != "— none —":
                st.session_state.compare_blocks_r = blocks_from_template(tpl_r)
                st.rerun()
            st.markdown("**Or add single operator:**")
            op_choice_r = st.selectbox("Operator", list(OPERATORS.keys()), key="cmp_op_r",
                                       format_func=lambda k: f"{OPERATORS[k]['icon']} {OPERATORS[k]['label']}")
            if st.button("Add operator →", key="cmp_add_r", use_container_width=True):
                st.session_state.compare_blocks_r.append({"id": next_id(), "type": op_choice_r, "value": ""})
                st.rerun()

        query_r = render_query_builder("cmp_r", "compare_blocks_r")

        if query_r:
            c_max_r, c_btn_r = st.columns([2, 1])
            with c_max_r:
                max_r = st.slider("Max results", 1, 30, 10, key="cmp_max_r")
            with c_btn_r:
                if st.button("🔍 Search B", use_container_width=True, type="primary", key="cmp_search_r"):
                    st.session_state.compare_query_r = query_r
                    with st.spinner("Searching…"):
                        st.session_state.compare_results_r = fetch_results(
                            query_r, max_results=max_r,
                            timelimit=st.session_state.timelimit,
                            region=st.session_state.region,
                        )

        if st.session_state.compare_results_r is not None:
            st.divider()
            st.markdown("#### Results B")
            render_result_cards(st.session_state.compare_results_r, st.session_state.compare_query_r, "cmp_r")


# ══════════════════════════════════════════════════
# TAB 3 — BATCH SEARCH
# ══════════════════════════════════════════════════
with tab_batch:
    st.markdown("## 🌐 Batch Search")
    st.caption("Run the same query across multiple data/research sites at once.")

    batch_query = st.text_input("Base query", placeholder="e.g. sentiment analysis dataset", key="batch_query_input")
    selected_sites = st.multiselect(
        "Search on these sites",
        options=list(BATCH_SITES.keys()),
        default=["🤗 Hugging Face", "📊 Kaggle", "🔬 arXiv", "💻 GitHub"],
        key="batch_sites_select",
    )
    b_max = st.slider("Results per site", 1, 10, 5, key="batch_max")

    if st.button("🚀 Run Batch Search", type="primary", key="batch_run",
                 disabled=not (batch_query and selected_sites)):
        site_queries = {
            label: f"{batch_query} site:{BATCH_SITES[label]}"
            for label in selected_sites
        }

        progress = st.progress(0, text="Starting…")
        results_map: dict[str, list] = {}

        # capture session state values in the main thread before spawning workers
        _timelimit = st.session_state.timelimit
        _region = st.session_state.region

        def _fetch(label: str, q: str) -> tuple[str, list | None]:
            return label, fetch_results(
                q, max_results=b_max,
                timelimit=_timelimit,
                region=_region,
            )

        with ThreadPoolExecutor(max_workers=min(len(site_queries), 5)) as executor:
            futures = {executor.submit(_fetch, lbl, q): lbl for lbl, q in site_queries.items()}
            done = 0
            for future in as_completed(futures):
                label, res = future.result()
                results_map[label] = res or []
                done += 1
                progress.progress(done / len(futures), text=f"Done: {label}")

        progress.empty()
        st.session_state.batch_results = results_map

    if st.session_state.batch_results:
        st.divider()
        for site_label, site_results in st.session_state.batch_results.items():
            domain = BATCH_SITES.get(site_label, site_label)
            count = len(site_results)
            with st.expander(f"{site_label}  —  {count} result(s)", expanded=count > 0):
                if not site_results:
                    st.warning("No results found for this site.")
                else:
                    # export buttons for each site
                    ec1, ec2 = st.columns(2)
                    safe_key = site_label.replace(" ", "_").replace("/", "_")
                    with ec1:
                        st.download_button(
                            "⬇️ CSV", data=to_csv_bytes(site_results),
                            file_name=f"{domain}_results.csv", mime="text/csv",
                            use_container_width=True, key=f"batch_csv_{safe_key}",
                        )
                    with ec2:
                        st.download_button(
                            "⬇️ JSON", data=to_json_bytes(site_results),
                            file_name=f"{domain}_results.json", mime="application/json",
                            use_container_width=True, key=f"batch_json_{safe_key}",
                        )
                    for i, r in enumerate(site_results, 1):
                        title = r.get("title", "(no title)")
                        href = r.get("href", "")
                        body = r.get("body", "")
                        st.markdown(
                            f"""<div style="border:1px solid #2d2d3e;border-radius:8px;padding:10px 14px;
                            margin-bottom:6px;background:#1a1a2e">
                            <div style="font-size:0.75rem;color:#888">#{i}</div>
                            <div style="font-weight:700;margin-bottom:2px">
                                <a href="{href}" target="_blank" style="color:#4A90D9;text-decoration:none">{title}</a>
                            </div>
                            <div style="font-size:0.75rem;color:#27AE60;margin-bottom:4px">{href}</div>
                            <div style="font-size:0.83rem;color:#ccc">{body}</div>
                            </div>""",
                            unsafe_allow_html=True,
                        )


# ══════════════════════════════════════════════════
# TAB 4 — HISTORY
# ══════════════════════════════════════════════════
with tab_history:
    st.markdown("## 📚 Search History")
    st.caption("Your last 50 searches this session. Click **Reload** to load a query back into the Builder.")

    if not st.session_state.history:
        st.info("No searches yet. Run a query in the **Builder** tab to see history here.")
    else:
        if st.button("🗑️ Clear history", key="clear_history"):
            st.session_state.history = []
            st.rerun()

        for hi, entry in enumerate(st.session_state.history):
            hc1, hc2, hc3 = st.columns([6, 1, 1])
            with hc1:
                st.markdown(
                    f"<div style='background:#1e1e2e;border-radius:6px;padding:8px 12px;margin-bottom:4px'>"
                    f"<span style='font-family:monospace;color:#4A90D9'>{entry['query']}</span><br>"
                    f"<span style='font-size:0.75rem;color:#888'>{entry['timestamp']}  ·  "
                    f"{entry['results_count']} result(s)</span></div>",
                    unsafe_allow_html=True,
                )
            with hc2:
                if st.button("Reload", key=f"hist_reload_{hi}", use_container_width=True):
                    st.session_state.blocks = [
                        {"id": next_id(), "type": b["type"], "value": b["value"]}
                        for b in entry["blocks"]
                    ]
                    st.rerun()
            with hc3:
                if st.button("🗑️", key=f"hist_del_{hi}", use_container_width=True):
                    st.session_state.history.pop(hi)
                    st.rerun()

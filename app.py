import base64
import urllib.parse
from datetime import datetime
import pandas as pd
import requests
import streamlit as st
from PIL import Image

try:
    from pyzbar.pyzbar import decode as decode_barcode
    BARCODE_AVAILABLE = True
except Exception:
    BARCODE_AVAILABLE = False

st.set_page_config(
    page_title="JW Resellers | Sourcing Scout",
    page_icon="🏷️",
    layout="centered",
)

st.markdown(
    """
    <style>
    .stButton>button { width: 100%; border-radius: 8px; font-weight: 600; }
    .verdict-buy {
        background-color: #16a34a; color: white; padding: 14px;
        border-radius: 10px; text-align: center; font-size: 1.25rem; font-weight: 700;
    }
    .verdict-maybe {
        background-color: #d97706; color: white; padding: 14px;
        border-radius: 10px; text-align: center; font-size: 1.25rem; font-weight: 700;
    }
    .verdict-pass {
        background-color: #dc2626; color: white; padding: 14px;
        border-radius: 10px; text-align: center; font-size: 1.25rem; font-weight: 700;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

CATEGORY_FEES = {
    "Clothing, Shoes & Accessories (13.6% + $0.40)": (0.136, 0.40),
    "Athletic Shoes > $150 (8% + $0.40)": (0.080, 0.40),
    "Toys, Collectibles & Cards (13.6% + $0.40)": (0.136, 0.40),
    "Electronics / Home Goods (13.6% + $0.40)": (0.136, 0.40),
    "Books / Media (15.3% + $0.40)": (0.153, 0.40),
}

SHIPPING_PRESETS = {
    "Poly Mailer (< 8 oz — Tees/Lightweight)": 4.75,
    "Poly Mailer (8–16 oz — Sweaters/Jeans)": 6.25,
    "USPS Padded Flat Rate Envelope": 9.30,
    "Shoe Box / Small Box (1–2 lbs)": 9.75,
    "Medium Box (2–4 lbs — Boots/Boxed Toys)": 13.50,
    "Large / Heavy Box (4–8 lbs)": 18.50,
    "Buyer Pays Calculated Shipping ($0 seller cost)": 0.00,
}

for key, default in [
    ("search_query", ""),
    ("detected_upc", ""),
    ("active_stats", None),
    ("sourcing_log", []),
    ("tp_avg_sold", 0.0),
    ("tp_avg_ship", 0.0),
    ("tp_sell_through", 0.0),
    ("tp_sellers", 0),
    ("est_sale_price", 45.00),
]:
    if key not in st.session_state:
        st.session_state[key] = default


@st.cache_data(ttl=6600, show_spinner=False)
def get_ebay_oauth_token(client_id: str, client_secret: str) -> str | None:
    url = "https://api.ebay.com/identity/v1/oauth2/token"
    creds = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Authorization": f"Basic {creds}",
    }
    data = {
        "grant_type": "client_credentials",
        "scope": "https://api.ebay.com/oauth/api_scope",
    }
    resp = requests.post(url, headers=headers, data=data, timeout=10)
    if resp.status_code == 200:
        return resp.json().get("access_token")
    return None


def query_ebay_active(query: str, gtin: str = "", image_bytes: bytes | None = None, condition: str = "Any"):
    client_id = st.secrets.get("EBAY_CLIENT_ID", "")
    client_secret = st.secrets.get("EBAY_CLIENT_SECRET", "")
    if not client_id or not client_secret:
        return {"error": "Missing EBAY_CLIENT_ID or EBAY_CLIENT_SECRET in Streamlit Secrets."}

    token = get_ebay_oauth_token(client_id, client_secret)
    if not token:
        return {"error": "eBay OAuth failed—verify your Production Client ID and reset Cert ID."}

    headers = {
        "Authorization": f"Bearer {token}",
        "X-EBAY-C-MARKETPLACE-ID": "EBAY_US",
        "Content-Type": "application/json",
    }

    cond_filter = ""
    if condition == "New / Sealed":
        cond_filter = "&filter=conditions:%7BNEW%7D"
    elif condition == "Pre-Owned":
        cond_filter = "&filter=conditions:%7BUSED%7D"

    if image_bytes:
        url = f"https://api.ebay.com/buy/browse/v1/item_summary/search_by_image?limit=25{cond_filter}"
        b64_img = base64.b64encode(image_bytes).decode()
        resp = requests.post(url, headers=headers, json={"image": b64_img}, timeout=15)
    elif gtin:
        url = f"https://api.ebay.com/buy/browse/v1/item_summary/search?gtin={urllib.parse.quote(gtin)}&limit=25{cond_filter}"
        resp = requests.get(url, headers=headers, timeout=12)
    else:
        url = f"https://api.ebay.com/buy/browse/v1/item_summary/search?q={urllib.parse.quote(query)}&limit=25{cond_filter}"
        resp = requests.get(url, headers=headers, timeout=12)

    if resp.status_code != 200:
        return {"error": f"eBay API HTTP {resp.status_code}: {resp.text[:200]}"}

    data = resp.json()
    items = data.get("itemSummaries", [])
    total = data.get("total", len(items))
    records = []
    for item in items:
        price_val = float(item.get("price", {}).get("value", 0))
        ship_opts = item.get("shippingOptions", [])
        ship_val = 0.0
        if ship_opts and "shippingCost" in ship_opts[0]:
            ship_val = float(ship_opts[0]["shippingCost"].get("value", 0))
        if price_val > 0:
            cats = item.get("categories", [])
            cat_name = cats[0].get("categoryName", "") if cats else ""
            records.append(
                {
                    "title": item.get("title", ""),
                    "landed": price_val + ship_val,
                    "cond": item.get("condition", ""),
                    "category": cat_name,
                    "url": item.get("itemWebUrl", ""),
                    "img": item.get("thumbnailImages", [{}])[0].get("imageUrl", "")
                    if item.get("thumbnailImages")
                    else item.get("image", {}).get("imageUrl", ""),
                }
            )

    if not records:
        return {"total": total, "records": []}

    landed_sorted = sorted(r["landed"] for r in records)
    median_active = landed_sorted[len(landed_sorted) // 2]
    return {
        "total": total,
        "low": landed_sorted[0],
        "median": median_active,
        "high": landed_sorted[-1],
        "records": records[:5],
    }


def build_sold_url(query: str, condition: str) -> str:
    params = {
        "_nkw": query.strip(),
        "LH_Sold": "1",
        "LH_Complete": "1",
        "_sop": "13",
    }
    if condition == "New / Sealed":
        params["LH_ItemCondition"] = "1000"
    elif condition == "Pre-Owned":
        params["LH_ItemCondition"] = "3000"
    return "https://www.ebay.com/sch/i.html?" + urllib.parse.urlencode(params)


def build_terapeak_url(query: str, condition: str, day_range: int = 90) -> str:
    params = {
        "marketplace": "EBAY-US",
        "keywords": query.strip(),
        "dayRange": str(day_range),
        "tabName": "SOLD",
    }
    if condition == "New / Sealed":
        params["conditionId"] = "1000"
    elif condition == "Pre-Owned":
        params["conditionId"] = "3000"
    return "https://www.ebay.com/sh/research?" + urllib.parse.urlencode(params)


# Sidebar API Status Check
with st.sidebar:
    st.header("⚙️ API Connection")
    if st.button("Test eBay Production API"):
        test_res = query_ebay_active("Free People sweater")
        if "error" in test_res:
            st.error(test_res["error"])
        else:
            st.success(f"Connected! Found {test_res.get('total', 0):,} active listings.")
    st.divider()
    st.caption(
        "**Note:** eBay does not expose Terapeak / Product Research sold data via public API. "
        "Use the one-tap deep links in Step 2 to open your signed-in Research tab, then plug the "
        "top summary bar numbers into the Quick-Check box."
    )

st.title("🏷️ JW Resellers Sourcing Scout")
st.caption("Camera UPC & Visual Match • Live Active Supply • Research Tab & Margin")

# STEP 1: Camera Scan
with st.expander("📸 Step 1: Camera Scan (Barcode or Visual Match)", expanded=True):
    scan_mode = st.radio(
        "Scan Mode",
        ["Barcode / UPC", "Visual Photo Match (Browse API)"],
        horizontal=True,
    )
    cam_photo = st.camera_input("Snap barcode or item")

    if cam_photo is not None:
        img = Image.open(cam_photo)
        if scan_mode == "Barcode / UPC":
            if BARCODE_AVAILABLE:
                decoded = decode_barcode(img)
                if decoded:
                    upc_code = decoded[0].data.decode("utf-8")
                    st.session_state.detected_upc = upc_code
                    st.session_state.search_query = upc_code
                    st.success(f"Detected Barcode: **{upc_code}**")
                    if st.button("Lookup UPC on eBay"):
                        st.session_state.active_stats = query_ebay_active(upc_code, gtin=upc_code)
                        if st.session_state.active_stats.get("records"):
                            st.session_state.search_query = st.session_state.active_stats["records"][0]["title"]
                else:
                    st.warning("No barcode detected—move closer or type brand/style below.")
            else:
                st.info("Install `libzbar0` + `pyzbar` for automatic UPC reading, or enter text below.")
        else:
            if st.button("Find Visually Similar Items on eBay"):
                st.session_state.active_stats = query_ebay_active("", image_bytes=cam_photo.getvalue())
                if st.session_state.active_stats.get("records"):
                    st.session_state.search_query = st.session_state.active_stats["records"][0]["title"]

# STEP 2: Active Supply & Research Tab Deep Links
st.subheader("🔍 Step 2: Active Supply & Research Tab")

col_q, col_cond = st.columns([2, 1])
with col_q:
    item_query = st.text_input(
        "Brand / Style / UPC",
        value=st.session_state.search_query,
        placeholder="e.g., Fabletics leggings pockets",
    )
with col_cond:
    condition = st.selectbox("Condition", ["Any", "New / Sealed", "Pre-Owned"])

if st.button("Search Active eBay Listings"):
    if item_query.strip():
        st.session_state.active_stats = query_ebay_active(
            item_query.strip(),
            gtin=item_query.strip() if item_query.strip().isdigit() else "",
            condition=condition,
        )

if st.session_state.active_stats:
    stats = st.session_state.active_stats
    if "error" in stats:
        st.error(stats["error"])
    elif stats.get("records"):
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Active Supply", f"{stats['total']:,}")
        c2.metric("Active Low", f"${stats['low']:.2f}")
        c3.metric("Active Med", f"${stats['median']:.2f}")
        c4.metric("Active High", f"${stats['high']:.2f}")

        with st.expander("Top Active Matches (Tap 'Use' to Refine Search)", expanded=False):
            for idx, rec in enumerate(stats["records"]):
                col_img, col_txt, col_btn = st.columns([1, 3, 1])
                with col_img:
                    if rec["img"]:
                        st.image(rec["img"], width=65)
                with col_txt:
                    st.markdown(f"**${rec['landed']:.2f}** — {rec['title']}")
                    st.caption(f"{rec['cond']} • {rec['category']}")
                with col_btn:
                    if st.button("Use", key=f"use_title_{idx}"):
                        st.session_state.search_query = rec["title"]
                        st.rerun()
    else:
        st.warning("0 active listings found for that exact query/barcode.")

if item_query.strip():
    sold_url = build_sold_url(item_query, condition)
    tp_90_url = build_terapeak_url(item_query, condition, day_range=90)
    tp_365_url = build_terapeak_url(item_query, condition, day_range=365)
    link_c1, link_c2, link_c3 = st.columns(3)
    with link_c1:
        st.link_button("📲 Sold Comps", sold_url, type="primary")
    with link_c2:
        st.link_button("📊 Research (90d)", tp_90_url)
    with link_c3:
        st.link_button("📅 Research (1yr)", tp_365_url)

# Optional Terapeak / Research Summary Input
with st.expander("📊 Plug In Research Tab Numbers (Auto-Prices & Checks Sell-Through)", expanded=True):
    r1, r2, r3, r4 = st.columns(4)
    with r1:
        tp_avg_sold = st.number_input("Avg Sold ($)", min_value=0.0, value=st.session_state.tp_avg_sold, step=0.50)
    with r2:
        tp_avg_ship = st.number_input("Avg Ship ($)", min_value=0.0, value=st.session_state.tp_avg_ship, step=0.25)
    with r3:
        tp_sell_through = st.number_input("Sell-Through (%)", min_value=0.0, max_value=1000.0, value=st.session_state.tp_sell_through, step=1.0)
    with r4:
        tp_sellers = st.number_input("Total Sellers", min_value=0, value=st.session_state.tp_sellers, step=1)

    st.session_state.tp_avg_sold = tp_avg_sold
    st.session_state.tp_avg_ship = tp_avg_ship
    st.session_state.tp_sell_through = tp_sell_through
    st.session_state.tp_sellers = tp_sellers

    if tp_avg_sold > 0:
        st.caption(f"Market Avg Landed Price: **${tp_avg_sold + tp_avg_ship:.2f}** (${tp_avg_sold:.2f} item + ${tp_avg_ship:.2f} shipping)")
        if st.button("Use Research Avg Sold Price in Step 3"):
            st.session_state.est_sale_price = tp_avg_sold
            st.rerun()

# STEP 3: Net Profit & Verdict
st.subheader("💰 Step 3: Net Profit & Verdict")

p1, p2 = st.columns(2)
with p1:
    buy_cost = st.number_input("Buy Price ($)", min_value=0.0, value=5.00, step=0.50)
with p2:
    est_sale_price = st.number_input(
        "Est. Sold Price ($)",
        min_value=0.0,
        value=st.session_state.est_sale_price,
        step=1.00,
    )
    st.session_state.est_sale_price = est_sale_price

ship_preset = st.selectbox("Package & Shipping Tier", list(SHIPPING_PRESETS.keys()))
est_shipping = st.number_input(
    "Outbound Shipping Cost ($)",
    min_value=0.0,
    value=SHIPPING_PRESETS[ship_preset],
    step=0.25,
)

cat_choice = st.selectbox("eBay Category Fee Tier", list(CATEGORY_FEES.keys()))
promoted_pct = st.slider("Promoted Listing Ad Rate (%)", min_value=0.0, max_value=15.0, value=2.0, step=0.5)

fee_rate, fixed_fee = CATEGORY_FEES[cat_choice]
total_fee_pct = fee_rate + (promoted_pct / 100.0)
ebay_fees = (est_sale_price * total_fee_pct) + fixed_fee
net_profit = est_sale_price - buy_cost - ebay_fees - est_shipping
roi = (net_profit / buy_cost * 100.0) if buy_cost > 0 else 0.0
break_even = (buy_cost + est_shipping + fixed_fee) / max(1.0 - total_fee_pct, 0.01)

m1, m2, m3 = st.columns(3)
m1.metric("Net Profit", f"${net_profit:.2f}")
m2.metric("ROI", f"{roi:.0f}%")
m3.metric("Break-Even", f"${break_even:.2f}")

# Verdict gated by BOTH profit and Sell-Through Rate (when entered)
low_velocity = (tp_sell_through > 0 and tp_sell_through < 20.0)
med_velocity = (20.0 <= tp_sell_through < 35.0)

if net_profit >= 15.0 and roi >= 100.0 and not low_velocity:
    if med_velocity:
        verdict = "MAYBE"
        st.markdown(
            f'<div class="verdict-maybe">⚠️ MAYBE (Slow {tp_sell_through:.1f}% STR) — ${net_profit:.2f} Net</div>',
            unsafe_allow_html=True,
        )
    else:
        verdict = "BUY"
        str_txt = f" • {tp_sell_through:.1f}% STR" if tp_sell_through > 0 else ""
        st.markdown(
            f'<div class="verdict-buy">✅ STRONG BUY — ${net_profit:.2f} Net ({roi:.0f}% ROI{str_txt})</div>',
            unsafe_allow_html=True,
        )
elif net_profit >= 8.0 and roi >= 50.0 and not low_velocity:
    verdict = "MAYBE"
    st.markdown(
        f'<div class="verdict-maybe">⚠️ MAYBE / ONLY IF FAST MOVER — ${net_profit:.2f} Net</div>',
        unsafe_allow_html=True,
    )
else:
    verdict = "PASS"
    reason = f"Low {tp_sell_through:.1f}% STR" if low_velocity else f"Only ${net_profit:.2f} Net"
    st.markdown(
        f'<div class="verdict-pass">🛑 PASS — {reason}</div>',
        unsafe_allow_html=True,
    )

# STEP 4: Sourcing Log
if st.button("➕ Save Item to Today's Sourcing Log"):
    st.session_state.sourcing_log.append(
        {
            "Time": datetime.now().strftime("%H:%M"),
            "Item": item_query or "Untitled Scan",
            "Condition": condition,
            "STR (%)": round(tp_sell_through, 1) if tp_sell_through > 0 else "",
            "Sellers": tp_sellers if tp_sellers > 0 else "",
            "Buy ($)": round(buy_cost, 2),
            "Est Sale ($)": round(est_sale_price, 2),
            "Ship ($)": round(est_shipping, 2),
            "Net Profit ($)": round(net_profit, 2),
            "ROI (%)": round(roi, 1),
            "Verdict": verdict,
        }
    )
    st.success("Logged!")

if st.session_state.sourcing_log:
    st.divider()
    st.subheader("📋 Today's Sourcing Run")
    df_log = pd.DataFrame(st.session_state.sourcing_log)
    st.dataframe(df_log, use_container_width=True, hide_index=True)
    csv_data = df_log.to_csv(index=False).encode("utf-8")
    st.download_button(
        "⬇️ Download Sourcing Log (CSV)",
        data=csv_data,
        file_name=f"jw_resellers_sourcing_{datetime.now().strftime('%Y%m%d')}.csv",
        mime="text/csv",
    )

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

# ---------------------------------------------------------
# Page Config & Mobile-First Styling
# ---------------------------------------------------------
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
        border-radius: 10px; text-align: center; font-size: 1.3rem; font-weight: 700;
    }
    .verdict-maybe {
        background-color: #d97706; color: white; padding: 14px;
        border-radius: 10px; text-align: center; font-size: 1.3rem; font-weight: 700;
    }
    .verdict-pass {
        background-color: #dc2626; color: white; padding: 14px;
        border-radius: 10px; text-align: center; font-size: 1.3rem; font-weight: 700;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

# ---------------------------------------------------------
# Category Fee & Shipping Presets (Origin: Crestview, FL)
# ---------------------------------------------------------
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

# ---------------------------------------------------------
# Session State Initialization
# ---------------------------------------------------------
if "search_query" not in st.session_state:
    st.session_state.search_query = ""
if "detected_upc" not in st.session_state:
    st.session_state.detected_upc = ""
if "active_stats" not in st.session_state:
    st.session_state.active_stats = None
if "sourcing_log" not in st.session_state:
    st.session_state.sourcing_log = []


# ---------------------------------------------------------
# eBay Browse API Helpers (Optional via st.secrets)
# ---------------------------------------------------------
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


def query_ebay_active(query: str, gtin: str = "", image_bytes: bytes | None = None):
    client_id = st.secrets.get("EBAY_CLIENT_ID", "")
    client_secret = st.secrets.get("EBAY_CLIENT_SECRET", "")
    if not client_id or not client_secret:
        return {"error": "No eBay API keys configured in st.secrets (using deep-link mode)."}

    token = get_ebay_oauth_token(client_id, client_secret)
    if not token:
        return {"error": "Failed to authenticate with eBay OAuth."}

    headers = {
        "Authorization": f"Bearer {token}",
        "X-EBAY-C-MARKETPLACE-ID": "EBAY_US",
        "Content-Type": "application/json",
    }

    if image_bytes:
        url = "https://api.ebay.com/buy/browse/v1/item_summary/search_by_image?limit=20"
        b64_img = base64.b64encode(image_bytes).decode()
        resp = requests.post(url, headers=headers, json={"image": b64_img}, timeout=15)
    elif gtin:
        url = f"https://api.ebay.com/buy/browse/v1/item_summary/search?gtin={urllib.parse.quote(gtin)}&limit=20"
        resp = requests.get(url, headers=headers, timeout=12)
    else:
        url = f"https://api.ebay.com/buy/browse/v1/item_summary/search?q={urllib.parse.quote(query)}&limit=20"
        resp = requests.get(url, headers=headers, timeout=12)

    if resp.status_code != 200:
        return {"error": f"eBay API HTTP {resp.status_code}: {resp.text[:160]}"}

    data = resp.json()
    items = data.get("itemSummaries", [])
    total = data.get("total", len(items))
    prices = []
    titles = []
    for item in items:
        price_val = float(item.get("price", {}).get("value", 0))
        ship_opts = item.get("shippingOptions", [])
        ship_val = 0.0
        if ship_opts and "shippingCost" in ship_opts[0]:
            ship_val = float(ship_opts[0]["shippingCost"].get("value", 0))
        if price_val > 0:
            prices.append(price_val + ship_val)
            titles.append(item.get("title", ""))

    if not prices:
        return {"total": total, "prices": [], "titles": titles}

    prices_sorted = sorted(prices)
    median_active = prices_sorted[len(prices_sorted) // 2]
    return {
        "total": total,
        "low": min(prices_sorted),
        "median": median_active,
        "high": max(prices_sorted),
        "titles": titles[:5],
    }


def build_sold_url(query: str, condition: str) -> str:
    params = {
        "_nkw": query.strip(),
        "LH_Sold": "1",
        "LH_Complete": "1",
        "_sop": "13",  # End date: recent first
    }
    if condition == "New / Sealed":
        params["LH_ItemCondition"] = "1000"
    elif condition == "Pre-Owned":
        params["LH_ItemCondition"] = "3000"
    return "https://www.ebay.com/sch/i.html?" + urllib.parse.urlencode(params)


def build_terapeak_url(query: str) -> str:
    encoded = urllib.parse.quote(query.strip())
    return f"https://www.ebay.com/sh/research?marketplace=EBAY-US&keywords={encoded}&dayRange=90&tabName=SOLD"


# ---------------------------------------------------------
# UI Header
# ---------------------------------------------------------
st.title("🏷️ JW Resellers Sourcing Scout")
st.caption("Camera UPC/Visual Scan • Signed-In Sold Comps • Net Margin Check")

# ---------------------------------------------------------
# STEP 1: Camera Scan or Manual Item Input
# ---------------------------------------------------------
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
                    if st.button("Lookup UPC on eBay Browse API"):
                        st.session_state.active_stats = query_ebay_active(upc_code, gtin=upc_code)
                        if st.session_state.active_stats.get("titles"):
                            st.session_state.search_query = st.session_state.active_stats["titles"][0]
                else:
                    st.warning("No barcode detected. Try moving closer or enter brand/style below.")
            else:
                st.info("Local `pyzbar` library not installed—enter UPC or keywords below.")
        else:
            if st.button("Search Visually Similar Active Listings"):
                st.session_state.active_stats = query_ebay_active("", image_bytes=cam_photo.getvalue())
                if st.session_state.active_stats.get("titles"):
                    st.session_state.search_query = st.session_state.active_stats["titles"][0]

# ---------------------------------------------------------
# STEP 2: Item Search & One-Tap Sold Comps Deep Links
# ---------------------------------------------------------
st.subheader("🔍 Step 2: Check Sold Comps")

col_q, col_cond = st.columns([2, 1])
with col_q:
    item_query = st.text_input(
        "Brand / Style / UPC",
        value=st.session_state.search_query,
        placeholder="e.g., Free People Miranda Sweater or 1917068",
    )
with col_cond:
    condition = st.selectbox("Condition", ["Any", "New / Sealed", "Pre-Owned"])

if st.button("Check Active Supply (Optional eBay API)"):
    if item_query.strip():
        st.session_state.active_stats = query_ebay_active(
            item_query.strip(),
            gtin=item_query.strip() if item_query.strip().isdigit() else "",
        )

if st.session_state.active_stats:
    stats = st.session_state.active_stats
    if "error" in stats:
        st.caption(f"ℹ️ {stats['error']}")
    elif "median" in stats:
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Active Count", stats["total"])
        c2.metric("Active Low", f"${stats['low']:.2f}")
        c3.metric("Active Med", f"${stats['median']:.2f}")
        c4.metric("Active High", f"${stats['high']:.2f}")
        if stats["titles"]:
            st.caption("Top active match: " + stats["titles"][0])

if item_query.strip():
    sold_url = build_sold_url(item_query, condition)
    terapeak_url = build_terapeak_url(item_query)
    link_c1, link_c2 = st.columns(2)
    with link_c1:
        st.link_button("📲 Open eBay Sold Comps", sold_url, type="primary")
    with link_c2:
        st.link_button("📊 Open Terapeak (90d)", terapeak_url)

# ---------------------------------------------------------
# STEP 3: Net Profit & Buy / Pass Decision
# ---------------------------------------------------------
st.subheader("💰 Step 3: Net Profit & Verdict")

p1, p2 = st.columns(2)
with p1:
    buy_cost = st.number_input("Buy Price ($)", min_value=0.0, value=8.00, step=0.50)
with p2:
    est_sale_price = st.number_input("Est. Sold Price ($)", min_value=0.0, value=45.00, step=1.00)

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

if net_profit >= 15.0 and roi >= 100.0:
    verdict = "BUY"
    st.markdown(f'<div class="verdict-buy">✅ STRONG BUY — ${net_profit:.2f} Net ({roi:.0f}% ROI)</div>', unsafe_allow_html=True)
elif net_profit >= 8.0 and roi >= 50.0:
    verdict = "MAYBE"
    st.markdown(f'<div class="verdict-maybe">⚠️ MAYBE / ONLY IF FAST MOVER — ${net_profit:.2f} Net</div>', unsafe_allow_html=True)
else:
    verdict = "PASS"
    st.markdown(f'<div class="verdict-pass">🛑 PASS — Only ${net_profit:.2f} Net</div>', unsafe_allow_html=True)

# ---------------------------------------------------------
# STEP 4: Sourcing Run Log & CSV Export
# ---------------------------------------------------------
if st.button("➕ Save Item to Today's Sourcing Log"):
    st.session_state.sourcing_log.append(
        {
            "Time": datetime.now().strftime("%H:%M"),
            "Item": item_query or "Untitled Scan",
            "Condition": condition,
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

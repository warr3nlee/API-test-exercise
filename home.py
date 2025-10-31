# scrape_oos/home.py
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout
import re, csv, os, sys
from datetime import datetime
from zoneinfo import ZoneInfo

# ------------- CONFIG -------------
URL = "https://www.riderawrr.com/collections/parts"  
OUTPUT_CSV = "oos_products.csv"  
TIMEZONE = "America/Los_Angeles"

# Google Sheets (for append)
SPREADSHEET_ID = "1VwMzDKzKJqammQ5ASan7kR3QbCMTQ7LVnhF-2xus9TM"
SHEET_RANGE = "Sheet1!A:C"  
ENABLE_SHEETS_APPEND = True  # set False to skip appending
# ----------------------------------

def norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip())

def today_mmddyyyy() -> str:
    return datetime.now(ZoneInfo(TIMEZONE)).strftime("%m/%d/%Y")

def main():
    date_str = today_mmddyyyy()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--disable-dev-shm-usage"])
        page = browser.new_page()
        page.set_default_timeout(15000)

        # Robust goto
        for attempt in range(3):
            try:
                page.goto(URL, wait_until="domcontentloaded")
                page.wait_for_load_state("networkidle", timeout=15000)
                break
            except PWTimeout:
                if attempt == 2:
                    browser.close()
                    raise
                page.reload(wait_until="domcontentloaded")

        def try_click_load_more():
            btn = page.get_by_role("button", name=re.compile(r"load\s*more|show\s*more|more products", re.I))
            if btn.count() == 0:
                fallback = page.locator('button:has-text("Load") >> visible=true')
                if fallback.count() > 0:
                    btn = fallback
                else:
                    return False
            try:
                before = page.locator("smootify-product").count()
                candidate = btn.first
                if candidate.is_enabled() and candidate.is_visible():
                    candidate.click()
                    # wait for count to grow
                    for _ in range(20):
                        page.wait_for_timeout(200)
                        now = page.locator("smootify-product").count()
                        if now > before:
                            return True
            except Exception:
                pass
            return False

        # Keep loading until stable
        last_count, stable_rounds = -1, 0
        for _ in range(80):
            clicked = try_click_load_more()
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            page.wait_for_timeout(500)
            page.evaluate("window.scrollTo(0, 0)")
            page.wait_for_timeout(200)
            count_now = page.locator("smootify-product").count()
            if count_now == last_count and not clicked:
                stable_rounds += 1
            else:
                stable_rounds = 0
            last_count = count_now
            if stable_rounds >= 2:
                break

        total_products = page.locator("smootify-product").count()
        oos_products = page.locator('smootify-product[data-stock="0"]')
        oos_count = oos_products.count()

        rows_page_order = []
        for i in range(oos_count):
            prod = oos_products.nth(i)

            # Title
            name = ""
            title_loc = prod.locator('h5[product="title"].product-title, h5.product-title, [product="title"]')
            if title_loc.count() > 0:
                try:
                    name = norm(title_loc.first.inner_text())
                except Exception:
                    name = ""
            if not name:
                link = prod.locator('a[product="url"]')
                if link.count() > 0:
                    try:
                        name = norm(link.first.inner_text())
                    except Exception:
                        name = ""
            if not name:
                continue

            # SKU
            sku = ""
            sku_loc = prod.locator('[variant="sku"]')
            if sku_loc.count() > 0:
                try:
                    sku = norm(sku_loc.first.inner_text())
                except Exception:
                    sku = ""

            rows_page_order.append((name, sku))

        # Dedup by non-empty SKU, preserve page order
        seen, deduped = set(), []
        for name, sku in rows_page_order:
            key = (sku or "").strip().lower()
            if key:
                if key in seen:
                    continue
                seen.add(key)
            deduped.append((name, sku))

        print(f"Total products found: {total_products}")
        print(f"OOS (raw): {len(rows_page_order)} | OOS (deduped): {len(deduped)}")
        for name, sku in deduped:
            print(f"- {name} ({sku})" if sku else f"- {name}")

        # --- CSV (with date as first column) ---
        write_csv(OUTPUT_CSV, deduped, date_str)
        print(f"\nWrote CSV to: {os.path.abspath(OUTPUT_CSV)}")

        # --- Google Sheets append (A=date, B=blank, C='product, sku') ---
        if ENABLE_SHEETS_APPEND and deduped:
            append_to_sheet(SPREADSHEET_ID, SHEET_RANGE, [
                [date_str, "", f"{n}, {s}"] if s else [date_str, "", n]
                for n, s in deduped
            ])
            print(f"Appended {len(deduped)} row(s) to Google Sheet.")

        browser.close()

def write_csv(path, data, date_str):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["date", "product_name", "sku"])  # 10/31/2025, product_name, sku
        for name, sku in data:
            w.writerow([date_str, name, sku])

def append_to_sheet(spreadsheet_id, range_a1, values):
    """
    Appends rows to Google Sheets:
    - Column A: Date (MM/DD/YYYY)
    - Column B: blank
    - Column C: "product, sku" (or just product if sku is empty)
    """
    # Lazy import so the script still runs even if Sheets libs are missing
    try:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build
    except Exception as e:
        print("Skipping Sheets append (google-api libraries not installed):", e)
        return

    # Credentials: set GOOGLE_APPLICATION_CREDENTIALS env var to your service-account JSON
    creds = None
    key_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if key_path and os.path.exists(key_path):
        creds = service_account.Credentials.from_service_account_file(
            key_path,
            scopes=["https://www.googleapis.com/auth/spreadsheets"]
        )
    else:
        print("Skipping Sheets append (GOOGLE_APPLICATION_CREDENTIALS not set or file missing).")
        return

    service = build("sheets", "v4", credentials=creds)
    body = {"values": values}
    service.spreadsheets().values().append(
        spreadsheetId=spreadsheet_id,
        range=range_a1,  # e.g., "Sheet1!A:C"
        valueInputOption="USER_ENTERED",
        insertDataOption="INSERT_ROWS",
        body=body
    ).execute()

if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("ERROR:", e)
        sys.exit(1)

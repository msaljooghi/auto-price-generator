"""بروزرسانی قیمت‌ها از API حسابفا.

جایگزین دو اسکریپت get_prices_api.py و update_prices.py است و همان کار را
می‌کند، ولی دو ایراد آن‌ها را ندارد:

  ۱. update_prices.py فایل قیمت‌ها را با کلید Code ایندکس می‌کرد؛ ردیف‌هایی
     که Code ندارند همه روی کلید None می‌افتادند و جز آخری‌شان حذف می‌شدند
     (۴ ردیف در هر اجرا گم می‌شد). اینجا روی خود لیست پیمایش می‌کنیم، پس
     هیچ ردیفی گم نمی‌شود.
  ۲. اگر کالایی در پاسخ API نبود، ‎SellPrice//1000‎ روی None کرش می‌کرد.
     اینجا این حالت را جدا می‌گیریم و ردیف را دست‌نخورده رها می‌کنیم.

نوشتن فایل از طریق poster.save_prices انجام می‌شود (اتمیک و زیر همان قفلی که
ربات موقع ساخت پوستر می‌گیرد)، پس با تغییر هم‌زمان قیمت‌ها تداخل ندارد.
"""

import json
import os

import requests

import poster

HESABFA_URL = "https://api.hesabfa.com/v1/item/getItems"

# این کلیدها در اسکریپت اصلی هم داخل کد بودند. کلید حساس است؛ بهتر است بعداً
# به متغیر محیطی منتقل شود، ولی رفتار فعلی را تغییر نمی‌دهیم.
API_KEY = "KmhgSTsfO6X2vKAwCy9YH6YJiLvko02k"
LOGIN_TOKEN = "79bffeaa566d220cd05db42466adfdcf3d3a72b6c98c9e302b3a1d3405a0f963dc68dcfe4ed5eb50c645ec7f30f31ed4"

REQUEST_TIMEOUT = 30
REQUEST_RETRIES = 3

# فایل خام پاسخ API؛ فقط برای اشکال‌زدایی نگه داشته می‌شود.
ITEMS_DATA_FILE = os.path.join(poster.BASE_DIR, 'items_data.json')


def _payload():
    return {
        "apiKey": API_KEY,
        "loginToken": LOGIN_TOKEN,
        "userId": "",
        "password": "",
        "queryInfo": {
            "sortBy": "Code",
            "sortDesc": "true",
            "take": "1000",
            "skip": "0",
        },
    }


def fetch_items(proxies=None):
    """پاسخ خام API را می‌گیرد و در صورت خطا، پیام فارسی قابل‌فهم می‌دهد."""
    last_error = None
    for attempt in range(1, REQUEST_RETRIES + 1):
        try:
            resp = requests.post(
                HESABFA_URL, json=_payload(), timeout=REQUEST_TIMEOUT, proxies=proxies
            )
            resp.raise_for_status()
            data = resp.json()
            break
        except requests.exceptions.ProxyError as e:
            # روی PythonAnywhere رایگان، پروکسی فقط به سایت‌های whitelist اجازه
            # می‌دهد و برای بقیه «403 Forbidden» می‌دهد. این خطای کد نیست؛ تلاش
            # مجدد هم فایده ندارد، پس همین‌جا با پیام واضح متوقف می‌شویم.
            raise RuntimeError(
                "پروکسی سرور اجازه‌ی اتصال به api.hesabfa.com را نداد "
                "(۴۰۳ Forbidden).\n"
                "روی حساب رایگان PythonAnywhere فقط سایت‌های داخل لیست سفید در "
                "دسترس‌اند. راه‌ها:\n"
                "• از پشتیبانی PythonAnywhere بخواهید api.hesabfa.com را "
                "whitelist کند (API مستند دارد).\n"
                "• یا حساب را ارتقا دهید.\n"
                "• یا آپدیت را روی سیستم خودتان بزنید و فقط "
                "cigarette_prices.json را آپلود کنید."
            ) from e
        except requests.exceptions.RequestException as e:
            last_error = e
    else:
        raise RuntimeError(f"ارتباط با سرور حسابفا برقرار نشد: {last_error}")

    if not data.get("Success"):
        raise RuntimeError(f"خطا از سمت حسابفا: {data.get('ErrorMessage') or 'نامشخص'}")

    # برای اشکال‌زدایی؛ اگر نوشتنش نشد، مانع بروزرسانی نمی‌شویم.
    try:
        with open(ITEMS_DATA_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=4)
    except OSError:
        pass

    return data


def _api_price_map(data):
    """نگاشت Code -> قیمت (هزار تومان) از پاسخ API.

    قیمت‌های صفر یا منفی و ردیف‌های بدون Code/SellPrice کنار گذاشته می‌شوند.
    """
    price_map = {}
    for item in data.get("Result", {}).get("List", []) or []:
        code = item.get("Code")
        sell = item.get("SellPrice")
        if code is None or sell is None or sell <= 0:
            continue
        price_map[str(code)] = int(sell // 1000)
    return price_map


def update_prices_from_api(proxies=None):
    """قیمت‌های cigarette_prices.json را از API بروز می‌کند.

    خلاصه‌ای برمی‌گرداند: چه چیزهایی تغییر کرد، چه چیزهایی ثابت ماند، و چه
    ردیف‌هایی به‌روز نشدند (بدون Code یا نبودن در پاسخ API).
    """
    data = fetch_items(proxies=proxies)
    price_map = _api_price_map(data)

    updated = []        # (نام، قیمت قدیم، قیمت جدید)
    unchanged = []      # نام
    no_code = []        # نام — ردیف Code ندارد
    not_in_api = []     # نام — Code هست ولی در پاسخ API نبود

    with poster.LOCK:
        prices = poster.load_prices()
        for row in prices:
            code = row.get("Code")
            if not code:
                no_code.append(row["item"])
                continue

            new_price = price_map.get(str(code))
            if new_price is None:
                not_in_api.append(row["item"])
                continue

            old_price = row.get("price_thousands_toman")
            if new_price != old_price:
                row["price_thousands_toman"] = new_price
                updated.append((row["item"], old_price, new_price))
            else:
                unchanged.append(row["item"])

        # فقط وقتی می‌نویسیم که واقعاً چیزی عوض شده باشد.
        if updated:
            poster.save_prices(prices)

    return {
        "updated": updated,
        "unchanged": unchanged,
        "no_code": no_code,
        "not_in_api": not_in_api,
        "total": len(prices),
    }


if __name__ == "__main__":
    poster._force_utf8_console()
    summary = update_prices_from_api()
    print(f"کل: {summary['total']} | تغییر: {len(summary['updated'])} | "
          f"ثابت: {len(summary['unchanged'])} | بدون کد: {len(summary['no_code'])} | "
          f"خارج از API: {len(summary['not_in_api'])}")
    for name, old, new in summary["updated"]:
        print(f"  {name}: {old} -> {new}")

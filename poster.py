"""منطق مشترک تولید پوستر لیست قیمت ایران دخان.

هم ربات تلگرام (automation_bot.py) و هم اسکریپت دستی (generate_poster.py)
از همین ماژول استفاده می‌کنند تا کد در دو جا تکرار نشود.
"""

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import zlib
from datetime import datetime, timedelta, timezone

import jdatetime
from bs4 import BeautifulSoup

try:
    from PIL import Image
except ImportError:
    # بدون Pillow هم پوستر ساخته می‌شود، فقط نوار خالیِ ته عکس قابل تشخیص
    # و حذف نیست (پایین‌تر، PAGE_BG_RGBA را ببینید).
    Image = None

# --- مسیرها: همیشه نسبت به محل همین فایل، نه پوشه کاری فعلی ---
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PRICES_FILE = os.path.join(BASE_DIR, 'cigarette_prices.json')
TEMPLATE_FILE = os.path.join(BASE_DIR, 'irandokhan_final.html')
TEMP_HTML_FILE = os.path.join(BASE_DIR, 'temp_output.html')
FONTS_DIR = os.path.join(BASE_DIR, 'fonts')
OUTPUT_IMAGE_NAME = 'price_list_poster.png'
OUTPUT_IMAGE = os.path.join(BASE_DIR, OUTPUT_IMAGE_NAME)

# فونت‌هایی که هنگام رندر داخل HTML جاسازی می‌شوند.
# قالب فقط local() داشت، یعنی فونت باید روی سیستم‌عامل نصب می‌بود؛ روی سرور
# نصب نیست و پوستر با Tahoma ساخته می‌شد. با جاسازی، خروجی همه‌جا یکسان است.
# (نام فایل، وزن CSS)
FONT_FACES = (
    ('Peyda-SemiBold.ttf', 600),
    ('Peyda-Bold.ttf', 700),
    ('Peyda-Black.ttf', 900),
)
FONT_FAMILY = 'Peyda'

POSTER_SIZE = (960, 1280)  # نسبت 3:4 — تلگرام با نسبت بلندتر زیر عکس سفید می‌گذارد

# --- چرا فایل HTML سالم است ولی ته عکس خالی درمی‌آید ---
# کروم فقط داخل viewport نقاشی می‌کند، ولی عکس را به اندازه ‎--window-size‎
# می‌گیرد. روی بعضی سیستم‌ها (بسته به نسخه کروم و حالت headless) این دو برابر
# نیستند و viewport کوچک‌تر درمی‌آید. آن اختلاف یک نوار «اصلاً رنگ‌نخورده» ته
# عکس است؛ هیچ CSS ای پرش نمی‌کند، چون بیرون ناحیه‌ای است که کروم رَستر می‌کند.
# قالب هم ‎min-height: 100vh‎ دارد، یعنی پوستر دقیقاً تا ته viewport می‌آید و
# نه بیشتر. نوار شفاف می‌ماند و تلگرام موقع تبدیل، شفاف را سفید می‌کند.
#
# راه‌حل (بدون بریدن هیچ پیکسلی از خود پوستر):
#   ۱. پس‌زمینه پیش‌فرض را شفاف می‌گذاریم تا نوار رنگ‌نخورده قابل تشخیص باشد.
#   ۲. اندازه‌اش را یک بار می‌سنجیم و کش می‌کنیم.
#   ۳. پنجره را همان‌قدر بزرگ‌تر می‌گیریم تا ناحیه نقاشی‌شده دقیقاً ۹۶۰×۱۲۸۰ شود.
#   ۴. نوار شفافِ باقی‌مانده را دور می‌ریزیم.
# نتیجه: عکس دقیقاً به اندازه پوستر، پُر، و بدون هیچ فضای خالی.
_VIEWPORT_MARGIN = None  # (dw, dh) — یک بار در هر اجرای برنامه سنجیده می‌شود
_MAX_MARGIN = 600        # محافظ: اگر تشخیص خراب شد، پنجره غول‌آسا نسازیم

# قالب رنگ RRGGBBAA است (آزمایش شد؛ ARGB نیست).
# بدون Pillow نمی‌توان نوار را تشخیص داد، پس دست‌کم هم‌رنگ کف پوستر می‌شود
# تا به‌جای سفید، ادامه فوتر به نظر برسد.
PAGE_BG_RGBA = '00000000' if Image is not None else '4C2C4DFF'

# --- موتور رندر: کروم/کرومیوم در حالت headless ---
# قبلاً از html2image استفاده می‌شد، ولی آن کتابخانه خروجی خطای کروم را
# دور می‌ریزد و در صورت شکست فقط می‌فهمیدیم «فایلی ساخته نشد». حالا خودمان
# کروم را صدا می‌زنیم تا هم فلگ‌های لازم برای محیط‌های sandbox شده را بدهیم
# و هم پیام خطای واقعی را نشان دهیم.
CHROME_TIMEOUT = 90

CHROME_ENV_VARS = ('CHROME_BIN', 'CHROME_EXE', 'HTML2IMAGE_CHROME_BIN', 'HTML2IMAGE_CHROME_EXE')

CHROME_COMMANDS = (
    'chromium', 'chromium-browser', 'chrome', 'google-chrome',
    'google-chrome-stable', 'chrome-headless-shell', 'headless_shell',
    'chromium.exe', 'chrome.exe',
)

CHROME_UNIX_PATHS = (
    '/usr/bin/chromium', '/usr/bin/chromium-browser', '/usr/bin/google-chrome',
    '/usr/bin/google-chrome-stable', '/snap/bin/chromium',
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    '/usr/bin/google-chrome',
)

CHROME_WINDOWS_SUFFIXES = (
    r'Google\Chrome\Application\chrome.exe',
    r'Chromium\Application\chrome.exe',
    r'Microsoft\Edge\Application\msedge.exe',
)

# ایران از سال ۲۰۲۲ ساعت تابستانی ندارد، پس UTC+03:30 ثابت است.
IRAN_TZ = timezone(timedelta(hours=3, minutes=30))

PERSIAN_WEEKDAYS = ["شنبه", "یک‌شنبه", "دوشنبه", "سه‌شنبه", "چهارشنبه", "پنج‌شنبه", "جمعه"]


def _force_utf8_console():
    """کنسول ویندوز پیش‌فرض cp1252 است و چاپ متن فارسی را کرش می‌کند."""
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None and getattr(stream, 'encoding', '').lower() != 'utf-8':
                stream.reconfigure(encoding='utf-8', errors='replace')
        except Exception:
            pass


_force_utf8_console()

UNAVAILABLE = "---"
MIN_PRICE = 1
MAX_PRICE = 100_000

# ارقام فارسی و عربی -> لاتین
_DIGIT_TRANSLATION = str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789')

# قفل مشترک: ربات چندنخی است و خواندن/نوشتن فایل قیمت‌ها و تولید عکس
# نباید هم‌زمان توسط دو نخ انجام شود.
LOCK = threading.RLock()


# ================= اعداد و تاریخ =================

def to_persian_digits(text):
    persian_nums = {'0': '۰', '1': '۱', '2': '۲', '3': '۳', '4': '۴',
                    '5': '۵', '6': '۶', '7': '۷', '8': '۸', '9': '۹'}
    return ''.join(persian_nums.get(c, c) for c in str(text))


def get_shamsi_date():
    """تاریخ شمسیِ امروز به وقت تهران.

    قبلاً از یک API اینترنتی گرفته می‌شد و در صورت قطعی، بی‌سروصدا
    ۱۴۰۰/۰۱/۰۱ و روز «خطا» برمی‌گرداند و همان روی پوستر منتشر می‌شد.
    محاسبه محلی، این حالت خرابی را کاملاً حذف می‌کند.
    """
    today = datetime.now(IRAN_TZ).date()
    shamsi = jdatetime.date.fromgregorian(date=today)
    return shamsi.day, shamsi.month, shamsi.year, PERSIAN_WEEKDAYS[shamsi.weekday()]


# ================= ورودی قیمت =================

def parse_price(raw):
    """ورودی کاربر را به قیمت معتبر تبدیل می‌کند.

    ارقام فارسی/عربی، جداکننده هزارگان و فاصله را می‌پذیرد.
    در صورت نامعتبر بودن، ValueError با پیام فارسی می‌دهد.
    """
    text = (raw or '').strip().translate(_DIGIT_TRANSLATION)
    for junk in (',', '،', ' ', '‌', '٬'):
        text = text.replace(junk, '')

    if text in ('---', '--', '-', '—', 'ناموجود', 'نا موجود'):
        return UNAVAILABLE

    if not text.isdigit():
        raise ValueError("فقط عدد وارد کنید (یا --- برای ناموجود).")

    value = int(text)
    if not MIN_PRICE <= value <= MAX_PRICE:
        raise ValueError(f"قیمت باید عددی بین {MIN_PRICE} و {MAX_PRICE:,} هزار تومان باشد.")
    return value


# ================= فایل قیمت‌ها =================

def load_prices():
    with LOCK:
        with open(PRICES_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)

    if not isinstance(data, list):
        raise ValueError("ساختار فایل قیمت‌ها باید یک لیست باشد.")
    for row in data:
        if not isinstance(row, dict) or 'item' not in row or 'price_thousands_toman' not in row:
            raise ValueError(f"ردیف نامعتبر در فایل قیمت‌ها: {row!r}")
    return data


def save_prices(data):
    """ذخیره اتمیک: اول در فایل موقت، بعد جابه‌جایی.

    اگر وسط نوشتن خطایی رخ دهد، فایل اصلی سالم می‌ماند.
    """
    tmp_path = PRICES_FILE + '.tmp'
    with LOCK:
        with open(tmp_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=4)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, PRICES_FILE)


def item_token(name):
    """شناسه کوتاه و پایدار برای هر کالا بر اساس نامش.

    در callback_data تلگرام همراه ایندکس فرستاده می‌شود تا اگر ترتیب
    لیست عوض شد، قیمت کالای اشتباه تغییر نکند.
    """
    return format(zlib.crc32(str(name).strip().encode('utf-8')) & 0xFFFFFF, '06x')


def resolve_index(prices_data, idx, token):
    """ایندکس واقعی کالا را پیدا می‌کند و با token اعتبارسنجی می‌کند.

    اگر ترتیب لیست عوض شده باشد، کالا را با token پیدا می‌کند.
    اگر کالا دیگر وجود نداشته باشد، None برمی‌گرداند.
    """
    if 0 <= idx < len(prices_data) and item_token(prices_data[idx]['item']) == token:
        return idx
    for j, row in enumerate(prices_data):
        if item_token(row['item']) == token:
            return j
    return None


# ================= تولید پوستر =================

def render_html():
    """قیمت‌ها و تاریخ را در قالب می‌گذارد و فایل HTML موقت می‌سازد.

    لیست هشدارها را برمی‌گرداند: هر ناهمخوانی بین فایل قیمت‌ها و قالب
    (که قبلاً بی‌سروصدا نادیده گرفته می‌شد) اینجا گزارش می‌شود.
    """
    warnings = []

    day, month, year, weekday = get_shamsi_date()
    persian_date_str = to_persian_digits(f"{year}/{month:02d}/{day:02d}")

    price_map = {}
    for row in load_prices():
        name = str(row['item']).strip()
        if name in price_map:
            warnings.append(f"نام تکراری در فایل قیمت‌ها: «{name}» — فقط آخرین مقدار اعمال می‌شود.")
        price_map[name] = to_persian_digits(row['price_thousands_toman'])

    with open(TEMPLATE_FILE, 'r', encoding='utf-8') as f:
        soup = BeautifulSoup(f, 'html.parser')

    date_subs = soup.find_all('span', class_='date-sub')
    if len(date_subs) >= 2:
        date_subs[0].string = weekday
        date_subs[1].string = persian_date_str
    else:
        warnings.append("جای تاریخ در قالب پیدا نشد (span.date-sub) — تاریخ به‌روز نشد.")

    matched = set()
    for tr in soup.find_all('tr'):
        tds = tr.find_all('td')
        if len(tds) != 2:
            continue
        item_name = tds[0].text.strip()
        if item_name in price_map:
            tds[1].string = price_map[item_name]
            matched.add(item_name)
        else:
            warnings.append(f"ردیف «{item_name}» در قالب هست ولی در فایل قیمت‌ها نیست — قیمت قدیمی باقی ماند.")

    missing = [name for name in price_map if name not in matched]
    if missing:
        warnings.append("این کالاها در قالب پوستر ردیفی ندارند و نمایش داده نمی‌شوند: " + '، '.join(missing))

    warnings.extend(embed_fonts(soup))

    with open(TEMP_HTML_FILE, 'w', encoding='utf-8') as f:
        f.write(str(soup))

    return warnings


_font_css_cache = {}


def _font_css():
    """CSS فونت‌ها را می‌سازد و (بلوک‌ها، هشدارها) برمی‌گرداند.

    نتیجه بر اساس مسیر پوشه کش می‌شود تا هر بار ۶۰۰ کیلوبایت فونت دوباره
    خوانده و base64 نشود.
    """
    cached = _font_css_cache.get(FONTS_DIR)
    if cached is not None:
        return cached

    warnings = []
    blocks = []

    for filename, weight in FONT_FACES:
        path = os.path.join(FONTS_DIR, filename)
        if not os.path.isfile(path):
            warnings.append(f"فایل فونت «{filename}» در پوشه fonts/ نیست — این وزن جایگزین می‌شود.")
            continue
        with open(path, 'rb') as f:
            encoded = base64.b64encode(f.read()).decode('ascii')
        blocks.append(
            f"@font-face{{font-family:'{FONT_FAMILY}';"
            f"src:url(data:font/ttf;base64,{encoded}) format('truetype');"
            f"font-weight:{weight};font-style:normal;font-display:block;}}"
        )

    result = (blocks, warnings)
    _font_css_cache[FONTS_DIR] = result
    return result


def embed_fonts(soup):
    """فونت‌های پوشه fonts/ را به‌صورت data URI داخل HTML جاسازی می‌کند.

    قالب اصلی فقط local() داشت، پس فونت باید روی سیستم‌عامل نصب می‌بود.
    روی سرور نصب نیست و خروجی با Tahoma ساخته می‌شد. مسیر فایل هم جواب
    نمی‌دهد: کروم برای فونت‌ها روی file:// محدودیت CORS اعمال می‌کند و
    بی‌سروصدا نادیده می‌گیردشان. جاسازی base64 این مشکل را ندارد.
    """
    blocks, warnings = _font_css()
    warnings = list(warnings)

    if not blocks:
        warnings.append(
            "هیچ فونتی جاسازی نشد. پوشه fonts/ را کنار poster.py بگذارید، "
            "وگرنه پوستر با فونت پیش‌فرض سیستم ساخته می‌شود."
        )
        return warnings

    style = soup.new_tag('style')
    style.string = ''.join(blocks)

    # باید بعد از استایل قالب بیاید: در CSS وقتی دو @font-face یک خانواده و
    # وزن یکسان دارند، آخرین تعریف برنده است. اگر اول بگذاریم، قانون local()
    # قالب دوباره آن را بازنویسی می‌کند و روی سرور فونت از بین می‌رود.
    head = soup.head
    if head is not None:
        head.append(style)
    else:
        soup.insert(0, style)

    return warnings


def find_chrome():
    """مسیر کروم/کرومیوم را پیدا می‌کند یا None برمی‌گرداند."""
    for var in CHROME_ENV_VARS:
        path = os.environ.get(var)
        if path and os.path.isfile(path):
            return path

    for command in CHROME_COMMANDS:
        found = shutil.which(command)
        if found:
            return found

    if os.name == 'nt':
        for prefix_var in ('PROGRAMFILES(X86)', 'PROGRAMFILES', 'LOCALAPPDATA'):
            prefix = os.environ.get(prefix_var)
            if not prefix:
                continue
            for suffix in CHROME_WINDOWS_SUFFIXES:
                candidate = os.path.join(prefix, suffix)
                if os.path.isfile(candidate):
                    return candidate
    else:
        for candidate in CHROME_UNIX_PATHS:
            if os.path.isfile(candidate):
                return candidate

    return None


def _chrome_command(chrome, html_path, out_path, profile_dir, headless='--headless=new',
                    window=None):
    width, height = window or POSTER_SIZE
    return [
        chrome,
        headless,
        '--no-sandbox',              # روی سرورهای بدون sandbox کرنل لازم است
        '--disable-gpu',
        '--disable-dev-shm-usage',   # /dev/shm در کانتینرها اغلب خیلی کوچک است
        '--disable-software-rasterizer',
        '--no-first-run',
        '--no-default-browser-check',
        '--hide-scrollbars',
        '--force-device-scale-factor=1',
        # شفاف، تا ناحیه‌ای که کروم نقاشی نکرده قابل تشخیص و حذف باشد.
        f'--default-background-color={PAGE_BG_RGBA}',
        f'--user-data-dir={profile_dir}',
        f'--window-size={width},{height}',
        f'--screenshot={out_path}',
        _file_url(html_path),
    ]


def _file_url(path):
    from urllib.request import pathname2url
    return 'file:' + pathname2url(os.path.abspath(path))


def _run_chrome(html_path, out_path, window=None):
    """کروم را اجرا می‌کند؛ در صورت شکست، خطای واقعی را در پیام می‌آورد."""
    chrome = find_chrome()
    if chrome is None:
        raise RuntimeError(
            "کروم/کرومیوم روی این سیستم پیدا نشد.\n"
            "  • لینوکس:  sudo apt install chromium-browser\n"
            "  • یا مسیر آن را در متغیر محیطی CHROME_BIN بگذارید.\n"
            "  • روی PythonAnywhere کروم در دسترس نیست؛ پوستر را روی سیستم "
            "خودتان بسازید و فایل PNG را آپلود کنید."
        )

    # پروفایل موقت: بدون آن، دو اجرای هم‌زمان روی یک پروفایل قفل می‌خورند.
    profile_dir = tempfile.mkdtemp(prefix='poster-chrome-')
    result = None
    try:
        # کرومیوم قدیمی‌تر از نسخه ۱۰۹ فلگ ‎--headless=new‎ را نمی‌شناسد،
        # و کروم ۱۳۲ به بعد ‎--headless=old‎ را حذف کرده. پس اول جدید را
        # امتحان می‌کنیم و در صورت شکست، حالت ساده را.
        for headless in ('--headless=new', '--headless'):
            try:
                result = subprocess.run(
                    _chrome_command(chrome, html_path, out_path, profile_dir, headless, window),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    timeout=CHROME_TIMEOUT,
                )
            except subprocess.TimeoutExpired:
                raise RuntimeError(
                    f"کروم بعد از {CHROME_TIMEOUT} ثانیه پاسخ نداد و متوقف شد.\n"
                    f"مسیر کروم: {chrome}"
                ) from None
            except OSError as e:
                raise RuntimeError(f"اجرای کروم ناموفق بود ({chrome}): {e}") from None

            if os.path.exists(out_path):
                return chrome
    finally:
        shutil.rmtree(profile_dir, ignore_errors=True)

    output = (result.stdout or b'').decode('utf-8', 'replace').strip()
    # کروم ده‌ها خط هشدار بی‌ربط چاپ می‌کند؛ فقط انتهای خروجی مفید است.
    tail = '\n'.join(output.splitlines()[-15:]) or '(بدون خروجی)'
    raise RuntimeError(
        f"کروم اجرا شد ولی تصویری نساخت (کد خروج {result.returncode}).\n"
        f"مسیر کروم: {chrome}\n"
        f"خروجی کروم:\n{tail}"
    )


def _painted_box(image_path):
    """اندازه ناحیه‌ای که کروم واقعاً نقاشی کرده را برمی‌گرداند.

    پس‌زمینه پیش‌فرض شفاف است، پس هر پیکسل با آلفای غیرصفر یعنی «نقاشی شده».
    اگر تصویر کانال آلفا نداشته باشد یا کلاً شفاف باشد، None برمی‌گردد.
    """
    with Image.open(image_path) as img:
        if img.mode != 'RGBA':
            return None
        alpha = img.getchannel('A')
        return alpha.getbbox()  # (left, top, right, bottom) یا None


def _viewport_margin(html_path):
    """اختلاف «اندازه پنجره» و «ناحیه نقاشی‌شده» را یک بار می‌سنجد و کش می‌کند.

    یک عکس آزمایشی با اندازه اسمی می‌گیریم و می‌بینیم کروم چقدرش را رنگ کرده.
    خروجی (dw, dh) است: همان‌قدر باید به پنجره اضافه کنیم تا ناحیه نقاشی‌شده
    دقیقاً به اندازه پوستر شود.
    """
    global _VIEWPORT_MARGIN
    if _VIEWPORT_MARGIN is not None:
        return _VIEWPORT_MARGIN

    probe_dir = tempfile.mkdtemp(prefix='poster-probe-')
    probe = os.path.join(probe_dir, 'probe.png')
    try:
        _run_chrome(html_path, probe)
        box = _painted_box(probe)
        if box is None:
            _VIEWPORT_MARGIN = (0, 0)
        else:
            painted_w, painted_h = box[2], box[3]
            dw = max(0, min(POSTER_SIZE[0] - painted_w, _MAX_MARGIN))
            dh = max(0, min(POSTER_SIZE[1] - painted_h, _MAX_MARGIN))
            _VIEWPORT_MARGIN = (dw, dh)
    except Exception:
        # سنجش صرفاً بهینه‌سازی است؛ اگر شکست خورد، مسیر عادی ادامه پیدا کند.
        _VIEWPORT_MARGIN = (0, 0)
    finally:
        shutil.rmtree(probe_dir, ignore_errors=True)

    return _VIEWPORT_MARGIN


def _finalize_image(image_path):
    """نوار رنگ‌نخورده ته/کنار عکس را حذف و تصویر را مات (بدون آلفا) می‌کند.

    تلگرام شفافیت را سفید می‌کند، پس تصویر نهایی نباید کانال آلفا داشته باشد.
    """
    with Image.open(image_path) as img:
        if img.mode != 'RGBA':
            return
        box = img.getchannel('A').getbbox()
        painted = img.crop(box) if box else img.copy()
        # هر شفافیت باقی‌مانده روی کف پوستر پخش شود، نه روی سفید.
        flat = Image.new('RGB', painted.size, (76, 44, 77))
        flat.paste(painted, mask=painted.getchannel('A'))
    flat.save(image_path)


def generate_poster():
    """پوستر را می‌سازد و (مسیر تصویر، لیست هشدارها) برمی‌گرداند."""
    with LOCK:
        warnings = render_html()

        if os.path.exists(OUTPUT_IMAGE):
            os.remove(OUTPUT_IMAGE)

        if Image is None:
            # بدون Pillow: فقط رندر ساده. نوار احتمالیِ ته عکس هم‌رنگ فوتر
            # می‌شود ولی حذف نمی‌شود.
            _run_chrome(TEMP_HTML_FILE, OUTPUT_IMAGE)
            warnings.append(
                "کتابخانه Pillow نصب نیست؛ اگر ته پوستر فضای خالی دیدید، "
                "با «pip install Pillow» نصبش کنید تا خودکار حذف شود."
            )
            return OUTPUT_IMAGE, warnings

        dw, dh = _viewport_margin(TEMP_HTML_FILE)
        window = (POSTER_SIZE[0] + dw, POSTER_SIZE[1] + dh)

        _run_chrome(TEMP_HTML_FILE, OUTPUT_IMAGE, window)
        _finalize_image(OUTPUT_IMAGE)
        return OUTPUT_IMAGE, warnings


def generate_poster_bytes():
    """مثل generate_poster ولی محتوای تصویر را هم برمی‌گرداند.

    خواندن بایت‌ها داخل همان قفل انجام می‌شود، تا اگر ادمین دیگری هم‌زمان
    /publish بزند، فایل وسط ارسال بازنویسی نشود.
    """
    with LOCK:
        path, warnings = generate_poster()
        with open(path, 'rb') as f:
            return f.read(), warnings


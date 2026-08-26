import logging
import os
import threading
import time
import traceback

import requests
import telebot
from requests.adapters import HTTPAdapter
from telebot import apihelper, util
from telebot.types import (
    BotCommand,
    BotCommandScopeChat,
    BotCommandScopeDefault,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    MenuButtonCommands,
    ReplyKeyboardMarkup,
)
from urllib3.util.retry import Retry

import poster
from poster import (
    UNAVAILABLE,
    generate_poster_bytes,
    item_token,
    load_prices,
    parse_price,
    resolve_index,
    save_prices,
)
import prices_api

# ================= تنظیمات ربات =================
BOT_TOKEN = '8826426816:AAF6cS-AJ4FsbAm_rsUWffEb2XpJFVswxNs'
CHANNEL_ID = '@iran_dokhan'  # آیدی کانال شما
ITEMS_PER_PAGE = 12  # تعداد کالاها در هر صفحه

# آیدی عددی ادمین‌های مجاز. تا وقتی خالی باشد ربات به هیچ‌کس اجازه کار نمی‌دهد
# و در پاسخ، آیدی عددی شما را نشان می‌دهد تا اینجا اضافه کنید.
# مثال: ADMIN_IDS = {123456789}
ADMIN_IDS = {878970558, 5529596071}

# --- تنظیمات شبکه ---
# روی PythonAnywhere دسترسی مستقیم به اینترنت بسته است و همه ترافیک باید از
# پروکسی رد شود؛ روی یک سرور لینوکسی معمولی (VPS) هیچ پروکسی‌ای لازم نیست و
# گذاشتنش باعث خطا می‌شود. محیط خودش تشخیص داده می‌شود، پس همین یک فایل روی
# هر دو جا کار می‌کند و نیازی به نگه‌داشتن دو نسخه موازی نیست.
#
# برای تعیین دستی، متغیر محیطی BOT_PROXY را بگذارید:
#   BOT_PROXY=none                مستقیم، بدون پروکسی (سرور لینوکسی)
#   BOT_PROXY=env                 از HTTPS_PROXY/HTTP_PROXY محیط
#   BOT_PROXY=http://host:port    پروکسی مشخص
PYTHONANYWHERE_PROXY = 'http://proxy.server:3128'


def _detect_proxy():
    """پروکسی مناسب محیط فعلی را برمی‌گرداند (None یعنی اتصال مستقیم)."""
    override = (os.environ.get('BOT_PROXY') or '').strip()
    if override:
        return None if override.lower() in ('none', 'direct', 'off') else override

    # PythonAnywhere این متغیرها را در محیط اجرا می‌گذارد.
    if os.environ.get('PYTHONANYWHERE_DOMAIN') or os.environ.get('PYTHONANYWHERE_SITE'):
        return PYTHONANYWHERE_PROXY

    return None


PROXY = _detect_proxy()

# پروکسی‌های اشتراکی (مثل PythonAnywhere) گاهی روی برقراری تونل خطای 503
# می‌دهند. requests به‌صورت پیش‌فرض هیچ تلاش مجددی نمی‌کند و همان اولین 503
# کل درخواست را می‌کشد. نرخ خرابی مشاهده‌شده حدود ۲/۳ بود، پس ۱۰ تلاش احتمال
# شکست را به ~۲٪ می‌رساند. روی اتصال مستقیم این حجم تلاش لازم نیست و فقط
# باعث می‌شود خطای واقعی دیرتر دیده شود.
if PROXY:
    PROXY_RETRIES = 10     # تعداد تلاش مجدد برای هر درخواست
    PROXY_BACKOFF = 0.8    # ضریب فاصله بین تلاش‌ها
    PROXY_BACKOFF_MAX = 5  # سقف فاصله بین تلاش‌ها (ثانیه)
else:
    PROXY_RETRIES = 3
    PROXY_BACKOFF = 0.5
    PROXY_BACKOFF_MAX = 3
# ================================================

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
)
log = logging.getLogger('irandokhan')


def _build_retry():
    """شیء Retry با سقف backoff (اگر نسخه urllib3 پشتیبانی کند)."""
    kwargs = dict(
        total=PROXY_RETRIES,
        connect=PROXY_RETRIES,   # خطای برقراری تونل (503 پروکسی) اینجا می‌افتد
        read=PROXY_RETRIES,
        status=PROXY_RETRIES,
        status_forcelist=(502, 503, 504),
        backoff_factor=PROXY_BACKOFF,
        allowed_methods=None,    # روی POST هم تلاش مجدد کن
        raise_on_status=False,
    )
    try:
        # urllib3 >= 2: بدون سقف، فاصله‌ها نمایی بالا می‌روند (۰.۸، ۱.۶، ۳.۲، …)
        return Retry(backoff_max=PROXY_BACKOFF_MAX, **kwargs)
    except TypeError:
        # urllib3 1.x: سقف فقط به‌صورت صفت کلاس قابل تنظیم است
        retry = Retry(**kwargs)
        retry.BACKOFF_MAX = PROXY_BACKOFF_MAX
        return retry


def _build_session():
    """یک session با تلاش مجدد خودکار روی خطاهای پروکسی/اتصال."""
    retry = _build_retry()
    session = requests.sessions.Session()
    adapter = HTTPAdapter(max_retries=retry, pool_connections=4, pool_maxsize=8)
    session.mount('https://', adapter)
    session.mount('http://', adapter)
    return session


def _patch_telebot_session():
    """جایگزینی session داخلی telebot با نسخه دارای retry.

    telebot برای هر نخ یک session می‌سازد؛ ما همان ساختار را حفظ می‌کنیم و
    فقط adapter دارای retry را به آن می‌چسبانیم.
    """
    def _get_req_session(reset=False):
        return util.per_thread('req_session', _build_session, reset)

    apihelper._get_req_session = _get_req_session
    log.info(
        "✅ [v2] تلاش مجدد خودکار فعال شد — %s تلاش، backoff=%s، سقف=%ss",
        PROXY_RETRIES, PROXY_BACKOFF, PROXY_BACKOFF_MAX,
    )


def setup_network():
    """تنظیم پروکسی telebot بر اساس مقدار PROXY."""
    if PROXY is None:
        # پروکسی سیستمی را کنار بگذار؛ اگر پروکسی محیط خراب باشد (خطای 503
        # روی تونل) همه درخواست‌ها شکست می‌خورند حتی وقتی دسترسی مستقیم داریم.
        for var in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy', 'ALL_PROXY', 'all_proxy'):
            if os.environ.pop(var, None):
                log.info("پروکسی محیطی %s نادیده گرفته شد (اتصال مستقیم)", var)
        apihelper.proxy = {}
        log.info("اتصال: مستقیم (سرور لینوکسی معمولی)")
    elif PROXY == 'env':
        log.info("اتصال: از پروکسی متغیرهای محیطی")
    else:
        apihelper.proxy = {'http': PROXY, 'https': PROXY}
        log.info("اتصال: از طریق پروکسی %s", PROXY)


def _release_connection():
    """اتصال باز این نخ به پروکسی را می‌بندد.

    پروکسی‌های اشتراکی تعداد تونل هم‌زمان را محدود می‌کنند. اگر اتصال
    آزمایشی getMe باز بماند، اولین getUpdates (که در نخ دیگری اجرا می‌شود)
    تونل دوم می‌خواهد و 503 می‌گیرد.
    """
    try:
        apihelper._get_req_session().close()
        apihelper._get_req_session(reset=True)
    except Exception as e:
        log.debug("بستن اتصال ناموفق بود: %s", e)


def check_connection(retries=5, delay=5):
    """قبل از polling، اتصال به تلگرام را می‌سنجد و خطا را قابل‌فهم گزارش می‌کند.

    خطای 503 پروکسی معمولاً گذراست، پس چند بار تلاش می‌کنیم.
    """
    for attempt in range(1, retries + 1):
        try:
            me = bot.get_me()
            log.info("✅ اتصال برقرار شد — ربات: @%s", me.username)
            # تونل این نخ را آزاد کن تا نخ polling با محدودیت پروکسی برنخورد.
            _release_connection()
            return True
        except Exception as e:
            text = str(e)
            log.error("تلاش %s از %s برای اتصال ناموفق بود: %s", attempt, retries, e)

            if 'Unauthorized' in text or '401' in text:
                log.error("توکن ربات نامعتبر است — از BotFather توکن را بررسی کن.")
                return False

            if 'proxy' in text.lower() or 'tunnel' in text.lower():
                log.error(
                    "مشکل از لایه پروکسی است، نه از کد. PROXY فعلی: %r\n"
                    "  • خطای 503 روی تونل معمولاً گذراست؛ چند دقیقه بعد دوباره امتحان کن.\n"
                    "  • تست دستی:  curl -sS -o /dev/null -w '%%{http_code}\\n' https://api.telegram.org/\n"
                    "  • اگر curl جواب می‌دهد ولی ربات نه، مقدار PROXY را با پروکسی محیط یکی کن.",
                    PROXY,
                )

            if attempt < retries:
                time.sleep(delay)
    return False

bot = telebot.TeleBot(BOT_TOKEN)


# ================= احراز هویت =================

def is_admin(user_id):
    return user_id in ADMIN_IDS


def deny(message):
    """پاسخ به کاربر غیرمجاز + نمایش آیدی عددی برای تنظیم اولیه."""
    uid = message.from_user.id
    log.warning("دسترسی رد شد: user_id=%s username=%s", uid, message.from_user.username)
    if not ADMIN_IDS:
        bot.reply_to(
            message,
            "⚠️ هنوز هیچ ادمینی تنظیم نشده و ربات غیرفعال است.\n\n"
            f"آیدی عددی شما: `{uid}`\n\n"
            "این عدد را در `automation_bot.py` داخل `ADMIN_IDS` بگذارید و ربات را دوباره اجرا کنید.",
            parse_mode='Markdown',
        )
    else:
        bot.reply_to(message, "⛔️ شما اجازه استفاده از این ربات را ندارید.")


def admin_only(handler):
    """دکوراتور: هندلر فقط برای ادمین‌ها اجرا می‌شود."""
    def wrapper(message):
        if not is_admin(message.from_user.id):
            deny(message)
            return
        return handler(message)

    wrapper.__name__ = handler.__name__
    return wrapper


# ================= ساخت کیبورد شیشه‌ای لیست کالاها =================

def get_items_keyboard(prices_data, page=0):
    markup = InlineKeyboardMarkup(row_width=1)
    total_items = len(prices_data)

    if total_items == 0:
        markup.row(InlineKeyboardButton("لیست کالاها خالی است", callback_data="ignore"))
        markup.row(InlineKeyboardButton("❌ بستن منو", callback_data="close_menu"))
        return markup

    total_pages = (total_items + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE
    page = max(0, min(page, total_pages - 1))

    start_idx = page * ITEMS_PER_PAGE
    end_idx = min(start_idx + ITEMS_PER_PAGE, total_items)

    # همراه ایندکس، یک شناسه پایدار از نام کالا هم می‌فرستیم تا اگر ترتیب
    # لیست عوض شد، قیمت کالای اشتباه تغییر نکند.
    for i in range(start_idx, end_idx):
        item = prices_data[i]
        btn_text = f"{item['item']} - {item['price_thousands_toman']}T"
        markup.add(InlineKeyboardButton(
            btn_text,
            callback_data=f"item_{i}_{page}_{item_token(item['item'])}",
        ))

    nav_buttons = []
    if page > 0:
        nav_buttons.append(InlineKeyboardButton("⬅️ صفحه قبل", callback_data=f"page_{page-1}"))
    if page < total_pages - 1:
        nav_buttons.append(InlineKeyboardButton("صفحه بعد ➡️", callback_data=f"page_{page+1}"))

    if nav_buttons:
        markup.row(*nav_buttons)

    markup.row(InlineKeyboardButton(f"صفحه {page + 1} از {total_pages}", callback_data="ignore"))
    markup.row(InlineKeyboardButton("❌ بستن منو", callback_data="close_menu"))

    return markup


LIST_TITLE = "📋 *لیست کالاها و قیمت فعلی:*\n\n👇 برای تغییر قیمت، روی کالای مورد نظر کلیک کنید:"


# ================= کیبورد پایین صفحه (منوها) =================
# تلگرام دکمه‌های reply را به‌صورت «پیام متنی معمولی» می‌فرستد، پس متن هر دکمه
# هم برچسبی است که کاربر می‌بیند و هم شناسه‌ای که با آن تشخیصش می‌دهیم.
# این متن‌ها نباید با ورودی قیمت اشتباه گرفته شوند.

BTN_UPDATE = '📝 تغییر قیمت'
BTN_SYNC = '🔄 آپدیت قیمت‌ها از API'
BTN_PUBLISH = '🖼 انتشار پوستر'
BTN_PREVIEW = '👁 پیش‌نمایش'
BTN_HELP = '❓ راهنما'
BTN_BACK = '🔙 بازگشت'
BTN_CANCEL = '❌ لغو'
BTN_UNAVAILABLE = '➖ ناموجود'
BTN_CONFIRM = '✅ تایید و انتشار'

# دکمه‌هایی که کار ناوبری می‌کنند (همه‌شان جز «ناموجود» که یک مقدار است).
NAV_BUTTONS = frozenset({
    BTN_UPDATE, BTN_SYNC, BTN_PUBLISH, BTN_PREVIEW, BTN_HELP,
    BTN_BACK, BTN_CANCEL, BTN_CONFIRM,
})

MENU_MAIN = 'main'
MENU_ITEMS = 'items'
MENU_PRICE = 'price'
MENU_PUBLISH = 'publish'

# کیبورد هر منو فقط گزینه‌های معنادار همان مرحله را نشان می‌دهد.
MENU_ROWS = {
    MENU_MAIN: ([BTN_SYNC], [BTN_UPDATE, BTN_PUBLISH], [BTN_PREVIEW, BTN_HELP]),
    MENU_ITEMS: ([BTN_SYNC], [BTN_PREVIEW, BTN_PUBLISH], [BTN_BACK]),
    MENU_PRICE: ([BTN_UNAVAILABLE], [BTN_BACK, BTN_CANCEL]),
    MENU_PUBLISH: ([BTN_CONFIRM], [BTN_PREVIEW, BTN_BACK]),
}

# «بازگشت» در هر منو یک پله به منوی والد می‌رود.
BACK_TARGET = {
    MENU_PRICE: MENU_ITEMS,
    MENU_ITEMS: MENU_MAIN,
    MENU_PUBLISH: MENU_MAIN,
    MENU_MAIN: MENU_MAIN,
}

MAIN_TITLE = (
    "🏠 *منوی اصلی*\n\n"
    "از دکمه‌های پایین صفحه استفاده کنید."
)

ITEMS_TITLE = "📝 *تغییر قیمت*"

HELP_TITLE = (
    "❓ *راهنما*\n\n"
    f"🔹 «{BTN_SYNC}» — گرفتن قیمت‌های تازه از API و بروزرسانی خودکار\n"
    f"🔹 «{BTN_UPDATE}» — دیدن لیست کالاها و ویرایش دستی قیمت\n"
    f"🔹 «{BTN_PREVIEW}» — ساخت پوستر و دیدنش فقط در همین چت\n"
    f"🔹 «{BTN_PUBLISH}» — ساخت پوستر و انتشار در کانال\n"
    f"🔹 «{BTN_BACK}» — یک پله برگشتن به منوی قبلی\n\n"
    "برای فرمان‌ها لازم نیست چیزی تایپ کنید؛ دکمه *Menu* کنار کادر نوشتن را "
    "بزنید تا لیست فرمان‌ها بالا بیاید.\n\n"
    "برای جمع کردن دکمه‌های پایین صفحه، آیکون ⬚ کنار کادر نوشتن را بزنید "
    "(یا دکمه بازگشت گوشی). با همان آیکون دوباره باز می‌شوند."
)


# ================= لیست فرمان‌ها برای دکمه Menu =================
# تلگرام این لیست را در دکمه «Menu» کنار کادر نوشتن نشان می‌دهد، پس ادمین
# به‌جای تایپ کردن فرمان، از لیست انتخابش می‌کند.
# محدودیت‌های تلگرام: نام فرمان فقط حروف کوچک انگلیسی/عدد/زیرخط (۱ تا ۳۲ نویسه)
# و توضیح ۱ تا ۲۵۶ نویسه.
BOT_COMMANDS = (
    ('start', '🏠 منوی اصلی'),
    ('sync', '🔄 آپدیت قیمت‌ها از API'),
    ('update', '📝 تغییر قیمت کالاها'),
    ('preview', '👁 پیش‌نمایش پوستر (فقط برای خودم)'),
    ('publish', '🖼 انتشار پوستر در کانال'),
    ('cancel', '❌ لغو عملیات جاری'),
    ('help', '❓ راهنما'),
)


def register_chat_commands(chat_id):
    """لیست فرمان‌ها و دکمه Menu را برای یک چت مشخص ثبت می‌کند."""
    commands = [BotCommand(name, desc) for name, desc in BOT_COMMANDS]
    try:
        bot.set_my_commands(commands, scope=BotCommandScopeChat(chat_id))
        # دکمه کنار کادر نوشتن باید «لیست فرمان‌ها» را باز کند، نه چیز دیگر.
        bot.set_chat_menu_button(chat_id, MenuButtonCommands())
        return True
    except Exception as e:
        # چت خصوصی با ربات باید یک بار شروع شده باشد، وگرنه تلگرام
        # chat not found می‌دهد. با اولین /start درست می‌شود.
        log.warning("ثبت فرمان‌ها برای چت %s ناموفق بود: %s", chat_id, e)
        return False


def register_commands():
    """لیست فرمان‌ها را به تلگرام می‌دهد تا زیر دکمه Menu دیده شود.

    فقط برای ادمین‌ها ثبت می‌شود؛ برای بقیه لیست خالی می‌گذاریم تا کاربر
    غیرمجاز فرمان‌هایی را نبیند که اجازه اجرایشان را ندارد.

    اگر این تابع شکست بخورد ربات باید بالا بیاید، چون همه کارها با کیبورد
    پایین صفحه هم انجام‌شدنی است؛ پس خطا فقط لاگ می‌شود.
    """
    try:
        bot.set_my_commands([], scope=BotCommandScopeDefault())
    except Exception as e:
        log.warning("پاک کردن لیست فرمان‌های عمومی ناموفق بود: %s", e)

    ok = sum(register_chat_commands(admin_id) for admin_id in ADMIN_IDS)
    if ok:
        log.info("✅ لیست %s فرمان برای %s ادمین در دکمه Menu ثبت شد", len(BOT_COMMANDS), ok)


# منوی فعلی و صفحه فعلی هر چت. ربات چندنخی است، پس دسترسی زیر قفل انجام می‌شود.
_CHAT_STATE = {}
_STATE_LOCK = threading.Lock()


def set_menu(chat_id, menu, page=None):
    """منوی فعلی چت را ثبت می‌کند (و در صورت نیاز شماره صفحه لیست را)."""
    with _STATE_LOCK:
        state = _CHAT_STATE.setdefault(chat_id, {'menu': MENU_MAIN, 'page': 0})
        state['menu'] = menu
        if page is not None:
            state['page'] = page


def get_menu(chat_id):
    with _STATE_LOCK:
        return _CHAT_STATE.get(chat_id, {}).get('menu', MENU_MAIN)


def get_page(chat_id):
    with _STATE_LOCK:
        return _CHAT_STATE.get(chat_id, {}).get('page', 0)


def keyboard_for(menu):
    """کیبورد پایین صفحه مخصوص یک منو."""
    # is_persistent باید False بماند. با True تلگرام کیبورد را «همیشه باز»
    # می‌کند و در عوض دکمه جمع‌کردن (آیکون شبکه‌ای کنار کادر نوشتن) را حذف
    # می‌کند و دکمه بک گوشی هم دیگر کیبورد را نمی‌بندد. با False همان دکمه
    # برمی‌گردد و ادمین می‌تواند کیبورد را ببندد و دوباره باز کند؛ دکمه‌ها
    # پاک نمی‌شوند، فقط جمع می‌شوند.
    # (one_time_keyboard اشتباه است: آن بعد از هر بار زدن دکمه کیبورد را
    #  می‌بندد، که در این ربات یعنی بعد از هر انتخاب باید دوباره بازش کرد.)
    markup = ReplyKeyboardMarkup(resize_keyboard=True, is_persistent=False)
    for row in MENU_ROWS[menu]:
        markup.row(*row)
    return markup


def switch_menu(chat_id, menu, text, page=None, parse_mode='Markdown'):
    """پیام text را با کیبورد منوی جدید می‌فرستد و منوی چت را عوض می‌کند.

    عوض کردن کیبورد پایین صفحه فقط با «فرستادن پیام تازه» ممکن است؛ با
    edit_message_reply_markup نمی‌شود، چون آن فقط کیبورد شیشه‌ای را می‌بیند.
    """
    set_menu(chat_id, menu, page)
    return bot.send_message(chat_id, text, reply_markup=keyboard_for(menu), parse_mode=parse_mode)


# ================= رفتن بین منوها =================

def show_welcome(chat_id):
    bot.clear_step_handler_by_chat_id(chat_id)
    switch_menu(
        chat_id,
        MENU_MAIN,
        "🚬 به ربات مدیریت قیمت‌های ایران دخان خوش آمدید!\n\n" + MAIN_TITLE,
    )


def show_main_menu(chat_id, notice=None):
    bot.clear_step_handler_by_chat_id(chat_id)
    text = f"{notice}\n\n{MAIN_TITLE}" if notice else MAIN_TITLE
    switch_menu(chat_id, MENU_MAIN, text)


def show_help(chat_id):
    bot.clear_step_handler_by_chat_id(chat_id)
    switch_menu(chat_id, MENU_MAIN, HELP_TITLE)


def show_items_menu(chat_id, page=None):
    """لیست کالاها را نشان می‌دهد و کیبورد پایین را به منوی «تغییر قیمت» می‌برد."""
    bot.clear_step_handler_by_chat_id(chat_id)

    try:
        prices_data = load_prices()
    except Exception as e:
        log.exception("خطا در بارگذاری فایل قیمت‌ها")
        show_main_menu(chat_id, f"❌ خطا در بارگذاری اطلاعات: {e}")
        return

    if page is None:
        page = get_page(chat_id)

    # کیبورد پایین را فقط وقتی می‌فرستیم که منو عوض شده باشد، وگرنه هر بار
    # برگشتن به لیست یک پیام اضافه به چت اضافه می‌کند.
    if get_menu(chat_id) != MENU_ITEMS:
        switch_menu(chat_id, MENU_ITEMS, ITEMS_TITLE, page=page)
    else:
        set_menu(chat_id, MENU_ITEMS, page=page)

    bot.send_message(
        chat_id,
        LIST_TITLE,
        reply_markup=get_items_keyboard(prices_data, page),
        parse_mode='Markdown',
    )


def show_publish_menu(chat_id):
    bot.clear_step_handler_by_chat_id(chat_id)
    switch_menu(
        chat_id,
        MENU_PUBLISH,
        "🖼 *انتشار پوستر*\n\n"
        f"پوستر با قیمت‌های فعلی ساخته و در کانال `{CHANNEL_ID}` منتشر می‌شود.\n\n"
        f"برای ادامه «{BTN_CONFIRM}» را بزنید، یا اول «{BTN_PREVIEW}» را ببینید.",
    )


def go_back(chat_id):
    """یک پله به منوی والدِ منوی فعلی برمی‌گردد."""
    target = BACK_TARGET.get(get_menu(chat_id), MENU_MAIN)
    if target == MENU_ITEMS:
        show_items_menu(chat_id)
    else:
        show_main_menu(chat_id)


def _api_proxies():
    """پروکسی مناسب برای درخواست‌های prices_api، هماهنگ با تنظیم PROXY ربات.

    روی PythonAnywhere همه ترافیک باید از پروکسی رد شود، پس اگر ربات پروکسی
    دارد، درخواست API هم باید از همان رد شود.
    """
    if PROXY and PROXY != 'env':
        return {'http': PROXY, 'https': PROXY}
    return None  # 'env' و None: بگذار requests خودش از محیط بردارد


def sync_prices_from_api(chat_id):
    """قیمت‌ها را از API حسابفا می‌گیرد و فایل را بروز می‌کند."""
    bot.clear_step_handler_by_chat_id(chat_id)
    msg = bot.send_message(chat_id, "⏳ در حال گرفتن قیمت‌ها از API...")

    try:
        summary = prices_api.update_prices_from_api(proxies=_api_proxies())
    except Exception as e:
        log.exception("خطا در بروزرسانی قیمت‌ها از API")
        bot.edit_message_text(
            f"❌ بروزرسانی از API ناموفق بود:\n{e}",
            chat_id=chat_id,
            message_id=msg.message_id,
        )
        return

    lines = [
        "✅ *بروزرسانی از API انجام شد.*",
        "",
        f"📊 کل کالاها: {summary['total']}",
        f"🔄 تغییر قیمت: {len(summary['updated'])}",
        f"➡️ بدون تغییر: {len(summary['unchanged'])}",
    ]
    if summary['no_code']:
        lines.append(f"⚠️ بدون کد (دستی بمانند): {len(summary['no_code'])}")
    if summary['not_in_api']:
        lines.append(f"⚠️ در API نبودند: {len(summary['not_in_api'])}")

    # فهرست تغییرها؛ برای پرهیز از پیام بیش‌ازحد بلند، سقف می‌گذاریم.
    if summary['updated']:
        lines.append("")
        lines.append("*تغییرها:*")
        shown = summary['updated'][:30]
        for name, old, new in shown:
            lines.append(f"• {name}: {old} ← {new}")
        extra = len(summary['updated']) - len(shown)
        if extra > 0:
            lines.append(f"… و {extra} مورد دیگر")

    bot.edit_message_text(
        '\n'.join(lines),
        chat_id=chat_id,
        message_id=msg.message_id,
        parse_mode='Markdown',
    )

    # اگر ادمین داخل لیست کالاها بود، لیست قیمت‌های قدیمی را نشان می‌داد؛
    # با قیمت‌های تازه دوباره فرستاده می‌شود.
    if summary['updated'] and get_menu(chat_id) == MENU_ITEMS:
        show_items_menu(chat_id)


def send_preview(chat_id):
    """پوستر را می‌سازد و فقط در همین چت می‌فرستد (به کانال نمی‌رود)."""
    msg = bot.send_message(chat_id, "⏳ در حال ساخت پیش‌نمایش...")
    try:
        photo_bytes, warnings = generate_poster_bytes()
    except Exception as e:
        log.exception("خطا در تولید پیش‌نمایش")
        bot.edit_message_text(
            f"❌ خطایی در تولید تصویر رخ داد:\n{e}",
            chat_id=chat_id,
            message_id=msg.message_id,
        )
        return

    bot.delete_message(chat_id, msg.message_id)
    bot.send_photo(chat_id, photo_bytes, caption="👁 پیش‌نمایش — این تصویر به کانال ارسال نشده است.")
    if warnings:
        bot.send_message(chat_id, "⚠️ هشدارها:\n" + '\n'.join(f"• {w}" for w in warnings))


def do_publish(chat_id):
    """پوستر را می‌سازد و در کانال منتشر می‌کند، بعد به منوی اصلی برمی‌گردد."""
    msg = bot.send_message(
        chat_id,
        "⏳ در حال تولید تصویر لیست قیمت...\nاین عملیات ممکن است چند ثانیه طول بکشد.",
    )

    try:
        photo_bytes, warnings = generate_poster_bytes()
    except Exception as e:
        log.exception("خطا در تولید پوستر")
        bot.edit_message_text(
            f"❌ خطایی در تولید تصویر رخ داد:\n{e}",
            chat_id=chat_id,
            message_id=msg.message_id,
        )
        return

    if warnings:
        # ناهمخوانی بین فایل قیمت‌ها و قالب قبلاً بی‌سروصدا نادیده گرفته می‌شد.
        bot.send_message(chat_id, "⚠️ هشدارها:\n" + '\n'.join(f"• {w}" for w in warnings))

    try:
        bot.send_photo(
            chat_id=CHANNEL_ID,
            photo=photo_bytes,
            caption="📋 لیست قیمت جدید محصولات\n\n🆔 @iran_dokhan",
        )
    except Exception as e:
        log.exception("خطا در ارسال به کانال")
        bot.edit_message_text(
            f"❌ تصویر ساخته شد ولی ارسال به کانال ناموفق بود:\n{e}\n\n"
            f"مطمئن شوید ربات در {CHANNEL_ID} ادمین است.",
            chat_id=chat_id,
            message_id=msg.message_id,
        )
        return

    bot.edit_message_text(
        "✅ تصویر با موفقیت تولید و به کانال ارسال شد!",
        chat_id=chat_id,
        message_id=msg.message_id,
    )
    show_main_menu(chat_id)


def route_button(message):
    """اگر متن پیام یکی از دکمه‌های ناوبری بود، اجرایش می‌کند و True برمی‌گرداند.

    این تابع از دو جا صدا زده می‌شود: هندلر معمولی دکمه‌ها، و
    process_new_price. دلیلش این است که telebot پیام‌ها را اول به هندلر
    مرحله‌بعد می‌دهد و آن پیام را از لیست حذف می‌کند، پس وقتی ربات منتظر
    قیمت است هیچ‌کدام از هندلرهای معمولی (حتی دستورها) اجرا نمی‌شوند.
    بدون این مسیردهی، زدن «بازگشت» وسط وارد کردن قیمت خطای «فقط عدد وارد
    کنید» می‌داد.
    """
    text = (message.text or '').strip()
    chat_id = message.chat.id

    if text not in NAV_BUTTONS:
        return False

    bot.clear_step_handler_by_chat_id(chat_id)

    if text == BTN_UPDATE:
        show_items_menu(chat_id, page=0)
    elif text == BTN_SYNC:
        sync_prices_from_api(chat_id)
    elif text == BTN_PUBLISH:
        show_publish_menu(chat_id)
    elif text == BTN_PREVIEW:
        send_preview(chat_id)
    elif text == BTN_HELP:
        show_help(chat_id)
    elif text == BTN_CANCEL:
        show_main_menu(chat_id, "❌ عملیات لغو شد.")
    elif text == BTN_BACK:
        go_back(chat_id)
    elif text == BTN_CONFIRM:
        do_publish(chat_id)

    return True


# هر فرمانِ دکمه Menu به یک تابع وصل است. هندلرهای پایین صفحه هم از همین
# جدول استفاده می‌کنند تا رفتار فرمان و دکمه هیچ‌وقت از هم جدا نیفتد.
COMMAND_ACTIONS = {
    'start': show_welcome,
    'help': show_help,
    'sync': sync_prices_from_api,
    'update': lambda chat_id: show_items_menu(chat_id, page=0),
    'preview': send_preview,
    'publish': show_publish_menu,
    'cancel': lambda chat_id: show_main_menu(chat_id, "❌ عملیات جاری لغو شد."),
}


def parse_command(text):
    """نام فرمان را از متن پیام درمی‌آورد، وگرنه None.

    تلگرام در گروه‌ها فرمان را به شکل «/update@BotName» می‌فرستد.
    """
    text = (text or '').strip()
    if not text.startswith('/'):
        return None
    name = text[1:].split()[0] if len(text) > 1 else ''
    name = name.split('@', 1)[0].lower()
    return name or None


def route_command(message):
    """اگر پیام یکی از فرمان‌های شناخته‌شده بود، اجرایش می‌کند و True برمی‌گرداند.

    مثل route_button از process_new_price هم صدا زده می‌شود: وقتی ربات منتظر
    قیمت است، telebot پیام را به هندلر فرمان‌ها نمی‌دهد. بدون این، انتخاب یک
    فرمان از دکمه Menu وسط وارد کردن قیمت بی‌اثر می‌ماند.
    """
    action = COMMAND_ACTIONS.get(parse_command(getattr(message, 'text', None)))
    if action is None:
        return False

    bot.clear_step_handler_by_chat_id(message.chat.id)
    action(message.chat.id)
    return True





# ================= هندلرهای ربات تلگرام =================

@bot.message_handler(commands=['start'])
@admin_only
def send_welcome(message):
    # اولین /start همان جایی است که تلگرام اجازه می‌دهد لیست فرمان‌های این چت
    # ثبت شود، پس اگر هنگام روشن شدن ربات ثبت نشده بود، اینجا جبران می‌شود.
    register_chat_commands(message.chat.id)
    show_welcome(message.chat.id)


@bot.message_handler(commands=['help'])
@admin_only
def help_command(message):
    show_help(message.chat.id)


@bot.message_handler(commands=['cancel'])
@admin_only
def cancel_command(message):
    COMMAND_ACTIONS['cancel'](message.chat.id)


@bot.message_handler(commands=['sync'])
@admin_only
def sync_command(message):
    COMMAND_ACTIONS['sync'](message.chat.id)


# ---- دکمه‌های کیبورد پایین صفحه ----
# باید قبل از reject_stranger ثبت شود؛ telebot هندلرها را به ترتیب ثبت
# امتحان می‌کند و روی اولین تطابق متوقف می‌شود.
@bot.message_handler(func=lambda m: is_admin(m.from_user.id) and (m.text or '').strip() in NAV_BUTTONS)
def handle_nav_button(message):
    route_button(message)


# ---- ارسال لیست کالاها ----
@bot.message_handler(commands=['update'])
@admin_only
def send_price_list(message):
    COMMAND_ACTIONS['update'](message.chat.id)



# ---- هندل کردن کلیک‌ها (Callback Queries) ----
@bot.callback_query_handler(func=lambda call: True)
def handle_query(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "⛔️ شما اجازه استفاده از این ربات را ندارید.", show_alert=True)
        return

    if call.data == "ignore":
        bot.answer_callback_query(call.id)
        return

    chat_id = call.message.chat.id
    message_id = call.message.message_id

    try:
        # 5. بستن منو (به فایل قیمت‌ها نیازی ندارد)
        if call.data == "close_menu":
            bot.delete_message(chat_id, message_id)
            # پیام لیست پاک می‌شود، پس کیبورد پایین هم باید به منوی اصلی
            # برگردد؛ وگرنه دکمه‌های «تغییر قیمت» بدون لیست باقی می‌مانند.
            show_main_menu(chat_id)
            bot.answer_callback_query(call.id)
            return

        # 4. انصراف کلی از آپدیت
        if call.data == "cancel_update":
            bot.edit_message_text(
                "❌ عملیات تغییر قیمت لغو شد.",
                chat_id=chat_id,
                message_id=message_id,
            )
            show_main_menu(chat_id)
            bot.answer_callback_query(call.id)
            return

        prices_data = load_prices()

        # 1. تغییر صفحه
        if call.data.startswith("page_"):
            page = int(call.data.split("_")[1])
            set_menu(chat_id, MENU_ITEMS, page=page)
            bot.edit_message_reply_markup(
                chat_id, message_id, reply_markup=get_items_keyboard(prices_data, page)
            )

        # 2. کلیک روی یک کالا برای تغییر قیمت
        elif call.data.startswith("item_"):
            _, raw_idx, raw_page, token = call.data.split("_", 3)
            page = int(raw_page)

            idx = resolve_index(prices_data, int(raw_idx), token)
            if idx is None:
                bot.answer_callback_query(
                    call.id, "این کالا دیگر در لیست نیست. /update را دوباره بزنید.", show_alert=True
                )
                return

            item_name = prices_data[idx]['item']
            current_price = prices_data[idx]['price_thousands_toman']

            # دکمه‌های شیشه‌ای «بازگشت/انصراف» حذف شدند؛ حالا همان کار را
            # کیبورد پایین صفحه انجام می‌دهد و دو سیستم ناوبری موازی نداریم.
            bot.edit_message_text(
                f"📦 کالای انتخاب شده: *{item_name}*\n"
                f"💵 قیمت فعلی: *{current_price}* هزار تومان\n\n"
                f"✏️ لطفاً قیمت جدید را (فقط به صورت عدد) ارسال کنید:",
                chat_id=chat_id,
                message_id=message_id,
                parse_mode='Markdown',
            )

            # مهم: قبل از ثبت هندلر جدید، هندلر قبلی را پاک می‌کنیم.
            # وگرنه اگر کاربر پشت سر هم روی دو کالا کلیک کند، یک عدد
            # روی هر دو کالا اعمال می‌شود.
            bot.clear_step_handler_by_chat_id(chat_id)
            switch_menu(
                chat_id,
                MENU_PRICE,
                f"✏️ منتظر قیمت جدید «{item_name}» هستم…\n"
                f"اگر ناموجود است دکمه «{BTN_UNAVAILABLE}» را بزنید.",
                page=page,
                parse_mode=None,
            )
            bot.register_next_step_handler_by_chat_id(
                chat_id, process_new_price, token, message_id, page
            )

        # 3. بازگشت به لیست
        elif call.data.startswith("back_"):
            page = int(call.data.split("_")[1])
            bot.clear_step_handler_by_chat_id(chat_id)
            set_menu(chat_id, MENU_ITEMS, page=page)
            bot.edit_message_text(
                LIST_TITLE,
                chat_id=chat_id,
                message_id=message_id,
                parse_mode='Markdown',
                reply_markup=get_items_keyboard(prices_data, page),
            )

    except telebot.apihelper.ApiTelegramException as e:
        # پیام بدون تغییر یا پاک‌شده — قابل چشم‌پوشی، ولی لاگ می‌شود.
        log.warning("خطای API تلگرام روی callback %r: %s", call.data, e)
    except Exception as e:
        log.exception("خطا در پردازش callback %r", call.data)
        try:
            bot.answer_callback_query(call.id, f"❌ خطا: {e}", show_alert=True)
            return
        except Exception:
            pass

    bot.answer_callback_query(call.id)


# ---- پردازش قیمت جدید وارد شده توسط کاربر ----
def process_new_price(message, token, prompt_message_id, page):
    chat_id = message.chat.id

    # در گروه، پیام ممکن است از کاربر دیگری باشد؛ هندلر را نگه می‌داریم
    # تا ادمین همچنان بتواند قیمت را بفرستد.
    if not is_admin(message.from_user.id):
        bot.register_next_step_handler_by_chat_id(
            chat_id, process_new_price, token, prompt_message_id, page
        )
        return

    # دکمه‌های کیبورد پایین صفحه و فرمان‌های دکمه Menu هر دو پیام متنی معمولی
    # هستند و telebot آن‌ها را اول به همین هندلر می‌دهد، نه به هندلرهای معمولی.
    # پس اینجا خودمان مسیردهی می‌کنیم تا «بازگشت» و «لغو» و فرمان‌ها وسط وارد
    # کردن قیمت هم کار کنند.
    if route_button(message) or route_command(message):
        return

    # کاربر ممکن است به‌جای عدد، عکس/استیکر/فایل بفرستد -> message.text = None
    if message.content_type != 'text' or not message.text:
        bot.reply_to(
            message,
            "❌ لطفاً قیمت را به صورت *متن عددی* بفرستید.\n"
            f"دوباره امتحان کنید یا «{BTN_CANCEL}» را بزنید.",
            parse_mode='Markdown',
        )
        bot.register_next_step_handler_by_chat_id(
            chat_id, process_new_price, token, prompt_message_id, page
        )
        return

    # دکمه «ناموجود» یک مقدار است، نه ناوبری. متنش با ایموجی شروع می‌شود و
    # parse_price آن را نمی‌شناسد، پس اینجا به مقدار استاندارد تبدیلش می‌کنیم.
    raw_text = message.text.strip()
    if raw_text == BTN_UNAVAILABLE:
        raw_text = UNAVAILABLE

    try:
        new_price = parse_price(raw_text)
    except ValueError as e:
        # فرمان‌های شناخته‌شده بالاتر مسیردهی شدند؛ این شاخه فقط برای فرمان
        # ناشناس است. رها کردن عملیات لازم است، وگرنه هندلر مرحله‌بعد جلوی
        # اجرای هر فرمان دیگری را می‌گیرد.
        if raw_text.startswith('/'):
            show_main_menu(chat_id, "❌ عملیات تغییر قیمت رها شد.\nاین فرمان شناخته نشد.")
            return
        bot.reply_to(
            message,
            f"❌ {e}\nدوباره امتحان کنید یا «{BTN_CANCEL}» را بزنید.",
        )
        bot.register_next_step_handler_by_chat_id(
            chat_id, process_new_price, token, prompt_message_id, page
        )
        return

    # خواندن، تغییر و نوشتن فایل زیر یک قفل، تا تغییر هم‌زمان دو ادمین گم نشود.
    try:
        with poster.LOCK:
            prices_data = load_prices()
            idx = resolve_index(prices_data, -1, token)
            if idx is None:
                bot.reply_to(message, "❌ این کالا دیگر در لیست نیست. /update را دوباره بزنید.")
                return

            item_name = prices_data[idx]['item']
            prices_data[idx]['price_thousands_toman'] = new_price
            save_prices(prices_data)
    except Exception as e:
        log.exception("خطا در ذخیره قیمت")
        bot.reply_to(message, f"❌ خطا در ذخیره اطلاعات: {e}")
        return

    shown = "ناموجود" if new_price == UNAVAILABLE else f"{new_price} هزار تومان"
    bot.reply_to(
        message,
        f"✅ قیمت «{item_name}» با موفقیت به *{shown}* تغییر یافت.",
        parse_mode='Markdown',
    )

    # برگشت خودکار به لیست، تا ادمین بتواند بدون زدن هیچ دستوری کالای بعدی
    # را هم ویرایش کند.
    show_items_menu(chat_id, page=page)



# ---- بخش تولید و ارسال به کانال ----
@bot.message_handler(commands=['publish'])
@admin_only
def publish_to_channel(message):
    # انتشار در کانال عمومی برگشت‌پذیر نیست، پس یک مرحله تایید اضافه شده و
    # این دستور مستقیم منتشر نمی‌کند؛ منوی تایید را باز می‌کند.
    COMMAND_ACTIONS['publish'](message.chat.id)


@bot.message_handler(commands=['preview'])
@admin_only
def preview_command(message):
    bot.clear_step_handler_by_chat_id(message.chat.id)
    COMMAND_ACTIONS['preview'](message.chat.id)



# ---- هر پیام دیگر از کاربر غیرمجاز ----
@bot.message_handler(func=lambda m: not is_admin(m.from_user.id))
def reject_stranger(message):
    deny(message)


# اجرای ربات
if __name__ == "__main__":
    if not ADMIN_IDS:
        log.warning(
            "ADMIN_IDS خالی است — ربات به هیچ‌کس اجازه کار نمی‌دهد. "
            "به ربات /start بدهید تا آیدی عددی‌تان را نشان دهد."
        )

    setup_network()
    _patch_telebot_session()

    # telebot هر خطای polling را با یک traceback کامل دو بار لاگ می‌کند.
    # حالا که خودمان تلاش مجدد داریم، این حجم لاگ فقط نویز است.
    telebot.logger.setLevel(logging.ERROR)
    telebot.logger.propagate = False

    if not check_connection():
        direct = PROXY is None
        log.error("❌ اتصال به تلگرام برقرار نشد. ربات اجرا نمی‌شود.")
        if direct:
            log.error(
                "اتصال مستقیم فعال است. اگر روی PythonAnywhere هستید، "
                "متغیر محیطی BOT_PROXY=http://proxy.server:3128 را بگذارید."
            )
        raise SystemExit(1)

    log.info("🤖 ربات با موفقیت روشن شد...")
    register_commands()
    while True:
        try:
            bot.infinity_polling(timeout=30, long_polling_timeout=30)
        except Exception:
            log.error("خطای غیرمنتظره در polling:\n%s", traceback.format_exc())
            time.sleep(15)



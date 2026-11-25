"""Mỗi sáng: lấy TẤT CẢ mẫu Coach Outlet JP giảm ≥30%, dưới 50.000円, gửi album ảnh qua Telegram.

Nguồn: shop Coach Outlet chính thức trên Rakuten Fashion.
  python coach_deals.py            # gửi thật
  python coach_deals.py --dry-run  # chỉ in ra, không gửi
  python coach_deals.py --limit 3  # chỉ lấy 3 mẫu (để thử)
  python coach_deals.py getid      # in chat_id của những ai đã nhắn bot
"""
import functools, html, json, os, sys, time, datetime
from pathlib import Path
import requests

SHOP = "https://brandavenue.rakuten.co.jp/ba/shop-coachoutlet/"
IMG = "https://shop.r10s.jp/stylife/cabinet/item/{folder}/{name}_{n}.jpg"
MIN_DISCOUNT = 30   # % giảm tối thiểu
MAX_PRICE = 50000   # giá bán phải dưới mức này (yên)
N_HOT = 20          # 20 mẫu đầu theo thứ tự bán chạy được gắn 🔥
PHOTOS_PER_ITEM = 4
TZ_HOURS = 9        # giờ Nhật, dùng cho ngày trên tin nhắn
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) coach-deals/1.0"}
CFG = Path(__file__).with_name("telegram.json")


def fetch(page=1):
    """Một trang 60 mẫu, sắp theo bán chạy (sort=2, 人気順)."""
    h = requests.get(SHOP, params={"sort": 2, "page": page}, headers=UA, timeout=30).text
    i = h.index("{", h.index("window.__INITIAL_STATE__"))
    state, _ = json.JSONDecoder().raw_decode(h, i)
    return state["item"]["data"]


def fetch_all():
    items = []
    for page in range(1, 50):  # shop hiện có ~12 trang; 50 là giới hạn an toàn
        data = fetch(page)
        if not data: break
        items += data
    return items


def yen(s):
    return int(s.replace(",", "").replace("円", ""))


WALLETS = {"財布", "コインケース・小銭入れ・札入れ", "名刺入れ・カードケース"}


def is_bag_or_wallet(cat):
    # "その他のバッグ" là dây đeo/phụ kiện túi -> bỏ
    return cat in WALLETS or (("バッグ" in cat or "リュック" in cat) and cat != "その他のバッグ")


def pick(items):
    seen, out = set(), []
    for x in items:
        key = (x["model_cd"], x["product_color_name"])
        if key in seen or x["inventory_exist_flg"] != 1 or not is_bag_or_wallet(x.get("category_m_name", "")): continue
        if x["discount_rate"] < MIN_DISCOUNT or yen(x["real_selling_price"]) >= MAX_PRICE: continue
        seen.add(key); out.append(x)
    return out


@functools.cache  # nhiều màu cùng tên mẫu -> chỉ dịch một lần
def translate(text, lang):
    # shortcut: endpoint web miễn phí, không chính thức của Google Translate; nếu bị chặn thì đổi sang API có key
    try:
        r = requests.get("https://translate.googleapis.com/translate_a/single",
                         params={"client": "gtx", "sl": "ja", "tl": lang, "dt": "t", "q": text}, timeout=20)
        r.raise_for_status()
        return html.escape("".join(seg[0] for seg in r.json()[0]))  # escape để & < không làm hỏng HTML của Telegram
    except Exception:
        return ""  # dịch lỗi thì vẫn gửi tên tiếng Nhật


def caption(x, i, n):
    name = x["product_name"].replace("【公式】", "").strip()
    names = "\n".join(f"{flag} {t}" for flag, t in (("🇬🇧", translate(name, "en")), ("🇻🇳", translate(name, "vi"))) if t)
    url = f"https://brandavenue.rakuten.co.jp/item/{x['model_cd']}/?product_color_cd={x['sku_cd']}"
    tag = "🔥 Bán chạy · " if i <= N_HOT else ""
    return (f"{tag}#{i}/{n}\n<b>{html.escape(name)}</b>\n{names}\nMàu: {x['product_color_name']}\n"
            f"Giá: <b>{x['real_selling_price']}</b>  (gốc <s>{x['fixed_price_add_tax']}</s>)  "
            f"<b>-{x['discount_rate']}%</b>\n{url}")


def photos(x):
    name = x["main_img"].rsplit("_", 1)[0].lower()          # QV4244-01_1.jpg -> qv4244-01
    folder = x["model_cd"].lower()[-3:]                       # qv4244 -> 244
    out = []
    for n in range(1, PHOTOS_PER_ITEM + 1):
        r = requests.get(IMG.format(folder=folder, name=name, n=n), headers=UA, timeout=30)
        if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/jpeg"):
            out.append(r.content)
    return out


def tg(cfg, method, **kw):
    for _ in range(10):
        r = requests.post(f"https://api.telegram.org/bot{cfg['token']}/{method}", timeout=60, **kw).json()
        if r.get("ok"): return r
        wait = r.get("parameters", {}).get("retry_after")
        if not wait: raise RuntimeError(f"Telegram {method}: {r.get('description')}")
        time.sleep(wait)
    raise RuntimeError(f"Telegram {method}: vẫn bị giới hạn tốc độ")


def send(cfg, chat_id, deals):
    today = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=TZ_HOURS)).strftime("%d/%m")
    tg(cfg, "sendMessage", data={"chat_id": chat_id, "parse_mode": "HTML",
       "text": f"☀️ <b>Coach Outlet JP – {today}</b>\n{len(deals)} mẫu giảm ≥{MIN_DISCOUNT}%, dưới {MAX_PRICE:,}円 👇"})
    failed = 0
    for x in deals:
        try:
            imgs = photos(x)  # tải lúc gửi, không giữ ~2000 ảnh trong RAM
            if imgs:
                media = [{"type": "photo", "media": f"attach://p{i}"} for i in range(len(imgs))]
                media[0] |= {"caption": x["cap"], "parse_mode": "HTML"}
                tg(cfg, "sendMediaGroup", data={"chat_id": chat_id, "media": json.dumps(media)},
                   files={f"p{i}": (f"p{i}.jpg", b) for i, b in enumerate(imgs)})
            else:
                tg(cfg, "sendMessage", data={"chat_id": chat_id, "text": x["cap"], "parse_mode": "HTML"})
        except Exception as e:  # một mẫu lỗi thì bỏ qua, gửi tiếp các mẫu khác
            failed += 1
            print("Lỗi", x["model_cd"], e)
        time.sleep(3)  # Telegram giới hạn ~20 tin/phút vào một chat
    return failed


def load_cfg():
    # Trên GitHub Actions lấy từ secrets (biến môi trường), trên máy lấy từ telegram.json
    if os.environ.get("TELEGRAM_TOKEN"):
        return {"token": os.environ["TELEGRAM_TOKEN"], "chat_id": os.environ["TELEGRAM_CHAT_ID"]}
    return json.loads(CFG.read_text("utf-8"))


def selftest():
    base = dict(model_cd="AB1234", product_color_name="BLACK", inventory_exist_flg=1, discount_rate=30, real_selling_price="49,999円",
                category_m_name="ショルダーバッグ")
    items = [base, {**base}, {**base, "model_cd": "X1", "discount_rate": 29}, {**base, "model_cd": "X2", "inventory_exist_flg": 0},
             {**base, "model_cd": "X3", "real_selling_price": "50,000円"}, {**base, "product_color_name": "BROWN"},
             {**base, "model_cd": "X4", "category_m_name": "その他のバッグ"}, {**base, "model_cd": "X5", "category_m_name": "ベルト"},
             {**base, "model_cd": "W1", "category_m_name": "財布"}]
    got = [(x["model_cd"], x["product_color_name"]) for x in pick(items)]
    assert got == [("AB1234", "BLACK"), ("AB1234", "BROWN"), ("W1", "BLACK")], got


if __name__ == "__main__":
    selftest()
    args = sys.argv[1:]
    cfg = None if "--dry-run" in args else load_cfg()
    if args == ["getid"]:
        for u in tg(cfg, "getUpdates")["result"]:
            c = (u.get("message") or {}).get("chat", {})
            print(c.get("id"), c.get("first_name") or c.get("title"))
        sys.exit()
    deals = pick(fetch_all())
    if "--limit" in args: deals = deals[:int(args[args.index("--limit") + 1])]
    for i, x in enumerate(deals, 1): x["cap"] = caption(x, i, len(deals))
    if cfg is None:
        for x in deals: print(x["cap"], "\n")
        print(f"Tổng: {len(deals)} mẫu")
    else:
        failed = 0
        for chat_id in str(cfg["chat_id"]).split(","):  # nhiều người nhận: "id1,id2"
            failed += send(cfg, chat_id.strip(), deals)
        print(f"Đã gửi {len(deals)} mẫu, lỗi {failed}")
        sys.exit(1 if failed else 0)

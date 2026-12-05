"""Mỗi sáng: lấy TẤT CẢ túi/ví Coach Outlet JP giảm ≥30%, dưới 50.000円, gửi ảnh ghép qua Telegram.

Nguồn: shop Coach Outlet chính thức trên Rakuten Fashion.
  python coach_deals.py            # gửi thật
  python coach_deals.py --dry-run  # chỉ in ra, không gửi
  python coach_deals.py --limit 3  # chỉ lấy 3 mẫu (để thử)
  python coach_deals.py getid      # in chat_id của những ai đã nhắn bot
"""
import functools, html, io, json, os, re, sys, time, datetime
from pathlib import Path
import requests
from PIL import Image, ImageChops, ImageDraw, ImageFont

SHOP = "https://brandavenue.rakuten.co.jp/ba/shop-coachoutlet/"
IMG = "https://shop.r10s.jp/stylife/cabinet/item/{folder}/{name}_{n}.jpg"
MIN_DISCOUNT = 30   # % giảm tối thiểu
MAX_PRICE = 50000   # giá bán phải dưới mức này (yên)
N_HOT = 20          # 20 mẫu bán chạy nhất được gắn 🔥
PHOTOS_PER_ITEM = 4
TZ_HOURS = 9        # giờ Nhật, dùng cho ngày trên tin nhắn
CONTACT = ("FB: Thư Ngô", "ZL: 0855525529")  # chữ ở chân ảnh ghép
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) coach-deals/1.0"}
HERE = Path(__file__).parent
CFG = HERE / "telegram.json"
MARK = HERE / "last_sent.txt"  # ngày đã gửi theo lịch, để các lượt lịch sau trong ngày bỏ qua
SEND_AT, EARLY = (7, 30), 90 * 60  # bắt đầu gửi 7:30 sáng; lượt lịch tới sớm quá 90 phút thì để lượt sau
FONTS = ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "C:/Windows/Fonts/arialbd.ttf"]

# loại Rakuten -> (hashtag, tên hiển thị); thứ tự ở đây = thứ tự gửi
CATS = {"ショルダーバッグ": ("tui_deo_vai", "Túi đeo vai"), "トートバッグ": ("tui_tote", "Túi tote"),
        "ハンドバッグ": ("tui_xach_tay", "Túi xách tay"), "ボディバッグ・ウエストポーチ": ("tui_bao_tu", "Túi bao tử"),
        "リュック・バックパック": ("balo", "Balo"), "ビジネスバッグ・ブリーフケース": ("cap_cong_so", "Cặp công sở"),
        "財布": ("vi", "Ví"), "コインケース・小銭入れ・札入れ": ("vi_xu", "Ví xu, ví tiền"),
        "名刺入れ・カードケース": ("vi_the", "Ví thẻ")}
OTHER = ("tui_khac", "Túi khác")


def jst_now():
    return datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=TZ_HOURS)


def wait_for_slot(now, last):
    """Lượt chạy theo lịch: số giây phải chờ tới 7:30, hoặc None nếu hôm nay đã gửi / còn sớm quá."""
    if last == now.date().isoformat(): return None
    wait = (now.replace(hour=SEND_AT[0], minute=SEND_AT[1], second=0, microsecond=0) - now).total_seconds()
    return None if wait > EARLY else max(wait, 0)


def today():
    return (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=TZ_HOURS)).strftime("%d/%m")


def sp(x):
    """Mã mẫu gắn ngày (#sp412_2611) để bấm vào không lẫn mẫu cùng số của hôm khác."""
    return f"#sp{x['no']}_{today().replace('/', '')}"


def state_of(url, waits=(30, 120, 300), **params):
    for wait in (*waits, None):  # Rakuten đôi khi trả 503 tạm thời; thử lại thưa dần
        r = requests.get(url, params=params, headers=UA, timeout=30)
        h = r.text
        if "window.__INITIAL_STATE__" in h:
            return json.JSONDecoder().raw_decode(h, h.index("{", h.index("window.__INITIAL_STATE__")))[0]
        print(f"Trang lạ {r.status_code} {r.url}: {h[:300]!r}", flush=True)
        if wait is None: raise RuntimeError(f"Không đọc được {r.url}")
        time.sleep(wait)


def fetch(page=1):
    """Một trang 60 mẫu, sắp theo bán chạy (sort=2, 人気順)."""
    return state_of(SHOP, sort=2, page=page)["item"]["data"]


def fetch_all():
    items = []
    for page in range(1, 50):  # shop hiện có ~12 trang; 50 là giới hạn an toàn
        data = fetch(page)
        time.sleep(1)  # đọc chậm cho lịch sự, dồn dập dễ bị Rakuten trả 503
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


TR_FILE = HERE / "translations.json"  # bản dịch đã có, lưu lại trong repo để mỗi ngày chỉ dịch mẫu mới
TR = json.loads(TR_FILE.read_text("utf-8")) if TR_FILE.exists() else {"en": {}, "vi": {}}


def translate_many(texts, lang):
    """Dịch các câu chưa có trong TR, gộp nhiều câu vào một lần gọi để Google không chặn (429)."""
    # shortcut: endpoint web miễn phí, không chính thức của Google Translate; nếu bị chặn lâu dài thì đổi sang API có key
    todo = sorted({t for t in texts if t and t not in TR[lang]})
    batches = []
    for t in todo:
        if batches and len("\n".join(batches[-1] + [t])) <= 3000: batches[-1].append(t)
        else: batches.append([t])
    for b in batches:
        for wait in (20, 60, None):
            try:
                r = requests.post("https://translate.googleapis.com/translate_a/single", data={"q": "\n".join(b)},
                                  params={"client": "gtx", "sl": "ja", "tl": lang, "dt": "t"}, timeout=30)
                r.raise_for_status()
                out = "".join(seg[0] for seg in r.json()[0]).split("\n")
                if len(out) == len(b): TR[lang].update(zip(b, (o.strip() for o in out)))
                break
            except Exception as e:
                if wait is None:  # vẫn bị chặn: gửi tiếng Nhật, ngày mai dịch tiếp
                    print("Dịch lỗi:", e); TR_FILE.write_text(json.dumps(TR, ensure_ascii=False, indent=0), "utf-8"); return
                time.sleep(wait)
        time.sleep(1)
    TR_FILE.write_text(json.dumps(TR, ensure_ascii=False, indent=0), "utf-8")


def tr(text, lang):
    return html.escape(TR[lang].get(text, ""))  # escape để & < không làm hỏng HTML của Telegram


def clean_name(x):
    return x["product_name"].replace("【公式】", "").strip()


def parse_exp(exp):
    """Mô tả Rakuten -> (kích thước, các dòng đặc điểm ngắn tiếng Nhật)."""
    m = re.search(r"縦([\d.]+)cm\s*[x×]\s*横([\d.]+)cm(?:\s*[x×]\s*マチ([\d.]+)cm)?", exp)
    size = (f"Cao {m[1]} × Rộng {m[2]}" + (f" × Dày {m[3]}" if m[3] else "") + " cm") if m else ""
    lines = [l.strip().lstrip("・").strip() for l in exp.split("【COACH")[0].split("<br>")[1:]]
    keep = [l for l in lines if 0 < len(l) <= 60 and not l.startswith(("※", "【")) and "表示価格" not in l
            and not (m and m[0] in l)]
    return size, keep[:6]


@functools.cache  # một lần cho mỗi mẫu, dùng chung cho mọi màu
def details(model_cd):
    time.sleep(1)  # ~480 trang chi tiết liền nhau: giãn ra để không bị 503
    try:
        exp = state_of(f"https://brandavenue.rakuten.co.jp/item/{model_cd}/", waits=(10,))["itemDetail"]["data"]["product"]["product_exp"]
    except Exception:
        return "", []
    return parse_exp(exp)


def cat_of(x):
    return CATS.get(x.get("category_m_name", ""), OTHER)


def price_tag(p):
    return next(f"#duoi{m}man" for m in (1, 2, 3, 5) if p < m * 10000)


def caption(x):
    name = clean_name(x)
    names = "\n".join(f"{flag} {t}" for flag, t in (("🇬🇧", tr(name, "en")), ("🇻🇳", tr(name, "vi"))) if t)
    size, jp = details(x["model_cd"])
    specs = []
    for t in filter(None, (tr(l, "vi") for l in jp)):  # caption Telegram tối đa 1024 ký tự -> đặc điểm giữ ≤350
        if sum(map(len, specs)) + len(t) < 350: specs.append(f"• {t}")
    specs = "\n".join(specs)
    url = f"https://brandavenue.rakuten.co.jp/item/{x['model_cd']}/?product_color_cd={x['sku_cd']}"
    lines = [f"{'🔥 Bán chạy · ' if x['hot'] else ''}{sp(x)} · #ngay{today().replace('/', '')}", f"<b>{html.escape(name)}</b>", names,
             f"Màu: {x['product_color_name']}", f"📏 {size}" if size else "", specs,
             f"Giá: <b>{x['real_selling_price']}</b>  (gốc <s>{x['fixed_price_add_tax']}</s>)  <b>-{x['discount_rate']}%</b>",
             f"#{cat_of(x)[0]} {price_tag(yen(x['real_selling_price']))}", url]
    return "\n".join(l for l in lines if l)


def font(size):
    for f in FONTS:
        if os.path.exists(f): return ImageFont.truetype(f, size)
    return ImageFont.load_default(size)


def fit(img, w, h):  # thu nhỏ vừa ô, phần thừa tô màu nền xám của ảnh
    cell = Image.new("RGB", (w, h), img.getpixel((2, 2)))
    img = img.copy(); img.thumbnail((w, h))
    cell.paste(img, ((w - img.width) // 2, (h - img.height) // 2))
    return cell


def collage(imgs, discount):
    """Ảnh 1 to bên trái, ảnh 2-4 xếp dọc bên phải, huy hiệu % giảm, chân ảnh có FB/Zalo + QR."""
    W, H, MAIN, FOOT, GAP = 1200, 1760, 790, 260, 8
    body, side_w = H - FOOT, W - MAIN - GAP
    ims = [Image.open(io.BytesIO(b)).convert("RGB") for b in imgs]
    out = Image.new("RGB", (W, H), "white")
    side = ims[1:4]  # mẫu ít ảnh: cột phải chia đều số ảnh có, 1 ảnh thì ảnh chính chiếm hết chiều ngang
    out.paste(fit(ims[0], MAIN if side else W, body), (0, 0))
    ch = (body - (len(side) - 1) * GAP) // max(len(side), 1)
    for k, im in enumerate(side):
        out.paste(fit(im, side_w, ch), (MAIN + GAP, k * (ch + GAP)))
    d = ImageDraw.Draw(out)
    d.ellipse((22, 22, 232, 232), fill=(225, 30, 45), outline="white", width=7)
    d.text((127, 92), "GIẢM", font=font(36), fill="white", anchor="mm")
    d.text((127, 150), f"{discount}%", font=font(64), fill="white", anchor="mm")
    d.rectangle((0, body, W, H), fill=(27, 27, 34))
    d.rectangle((0, body, W, body + 8), fill=(225, 30, 45))
    d.text((50, body + 45), CONTACT[0], font=font(76), fill="white")
    d.text((50, body + 145), CONTACT[1], font=font(76), fill="white")
    qr = Image.open(HERE / "qr.png").convert("RGB").resize((215, 215))
    out.paste(qr, (W - 215 - 45, body + 8 + (FOOT - 8 - 215) // 2))
    buf = io.BytesIO(); out.save(buf, "JPEG", quality=88)
    return buf.getvalue()


def photos(x):
    name = x["main_img"].rsplit("_", 1)[0].lower()          # QV4244-01_1.jpg -> qv4244-01
    folder = x["model_cd"].lower()[-3:]                       # qv4244 -> 244
    good, cut = [], []
    for n in range(1, 11):  # mỗi mẫu có ~5–10 ảnh; ưu tiên ảnh túi nguyên vẹn, ảnh người mẫu/cận cảnh xếp sau
        r = requests.get(IMG.format(folder=folder, name=name, n=n), headers=UA, timeout=30)
        if r.status_code != 200 or not r.headers.get("content-type", "").startswith("image/jpeg"): break
        (cut if not_product(Image.open(io.BytesIO(r.content)).convert("RGB")) else good).append(r.content)
        if len(good) == PHOTOS_PER_ITEM: break
    return (good + cut)[:PHOTOS_PER_ITEM]


def not_product(im):
    """Ảnh không phải ảnh sản phẩm trơn: có người mẫu (dáng người cao và hẹp), bị cắt sát khung, hoặc cận cảnh tràn viền."""
    W, H = im.size
    g = ImageChops.difference(im, Image.new("RGB", im.size, im.getpixel((2, 2)))).convert("L").point(lambda v: 255 if v > 25 else 0)
    bb = g.getbbox()
    if not bb: return False
    if min(bb[0] / W, bb[1] / H, 1 - bb[2] / W, 1 - bb[3] / H) < 0.03: return True  # tràn viền: cận cảnh/ảnh người
    if (bb[3] - bb[1]) / H >= 0.78 and (bb[2] - bb[0]) / W <= 0.65: return True     # cao gần hết khung mà hẹp: dáng người
    # dòng đầu/cuối có >20% điểm là vật thể (xét vài dòng vì viền JPEG hay lệch 1–2 px)
    dense = lambda y0: any(g.crop((0, y, W, y + 1)).histogram()[255] > 0.2 * W for y in range(y0, y0 + 6))
    # ảnh Coach: khung ảnh người mẫu nằm ở y≈150..1650 trên nền 1800 -> "sát khung" = trong 9% trên/dưới
    return (bb[1] <= 0.09 * H and dense(bb[1])) or (bb[3] >= 0.91 * H and dense(bb[3] - 6))


def index_msgs(deals):
    """Danh mục cả ngày, chia theo loại; bấm #spN để nhảy tới mẫu đó."""
    out, cur, last = [], f"📋 <b>Danh mục {today()}</b> – bấm mã #sp để xem mẫu, bấm 🔍 trong chat để tìm theo tên\n", None
    for x in deals:
        tag, label = cat_of(x)
        line = ("" if tag == last else f"\n<b>{label}</b> #{tag}\n") + \
               f"{sp(x)} {html.escape(x['vi'][:38])} · {x['real_selling_price']} -{x['discount_rate']}%\n"
        last = tag
        if len(cur) + len(line) > 4000: out.append(cur); cur = ""
        cur += line
    return out + [cur]


def tg(cfg, method, **kw):
    for _ in range(10):
        r = requests.post(f"https://api.telegram.org/bot{cfg['token']}/{method}", timeout=60, **kw).json()
        if r.get("ok"): return r
        wait = r.get("parameters", {}).get("retry_after")
        if not wait: raise RuntimeError(f"Telegram {method}: {r.get('description')}")
        time.sleep(wait)
    raise RuntimeError(f"Telegram {method}: vẫn bị giới hạn tốc độ")


def send(cfg, chats, deals):
    """Gửi từng mẫu cho mọi người nhận cùng lúc (ghép ảnh một lần), danh mục ở cuối rồi ghim."""
    for chat_id in chats:
        tg(cfg, "sendMessage", data={"chat_id": chat_id, "parse_mode": "HTML",
       "text": f"☀️ <b>Coach Outlet JP – {today()}</b>\n{len(deals)} túi/ví giảm ≥{MIN_DISCOUNT}%, dưới {MAX_PRICE:,}円 👇\n"
               f"Danh mục có ở cuối và được ghim lên đầu chat."})
    failed = 0
    for x in deals:
        try:
            imgs = photos(x)  # tải lúc gửi, không giữ ~1600 ảnh trong RAM
            pic = collage(imgs, x["discount_rate"]) if imgs else None
        except Exception as e:
            pic = None
            print("Lỗi ảnh", x["model_cd"], e)
        for chat_id in chats:
            try:
                if pic:
                    tg(cfg, "sendPhoto", data={"chat_id": chat_id, "caption": x["cap"], "parse_mode": "HTML"},
                       files={"photo": ("p.jpg", pic)})
                else:
                    tg(cfg, "sendMessage", data={"chat_id": chat_id, "text": x["cap"], "parse_mode": "HTML"})
            except Exception as e:  # một mẫu lỗi thì bỏ qua, gửi tiếp các mẫu khác
                failed += 1
                print("Lỗi", chat_id, x["model_cd"], e)
        time.sleep(3)  # Telegram giới hạn ~20 tin/phút vào một chat
    for chat_id in chats:
        first = None
        for text in index_msgs(deals):
            r = tg(cfg, "sendMessage", data={"chat_id": chat_id, "text": text, "parse_mode": "HTML"})
            first = first or r["result"]["message_id"]
        try:  # ghim danh mục mới nhất lên đầu chat
            tg(cfg, "pinChatMessage", data={"chat_id": chat_id, "message_id": first, "disable_notification": True})
        except Exception as e:
            print("Không ghim được:", e)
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
    size, specs = parse_exp("【公式】タイトル<br>長い説明文" + "あ" * 70 + "<br>・ナッパレザー<br>・縦18.5cmx横22cmxマチ8.5cm"
                            "<br>・表示価格はアウトレット価格<br>※注意<br>【COACHについて】・歴史")
    assert (size, specs) == ("Cao 18.5 × Rộng 22 × Dày 8.5 cm", ["ナッパレザー"]), (size, specs)
    def canvas(box):  # nền xám 1500x1800 với một khối đen
        im = Image.new("RGB", (1500, 1800), (240, 240, 240)); ImageDraw.Draw(im).rectangle(box, fill="black"); return im
    assert not not_product(canvas((400, 500, 1100, 1400)))   # túi nằm gọn giữa ảnh
    assert not not_product(canvas((400, 900, 1100, 1400)))   # ví cạnh trên thẳng nhưng không sát khung
    assert not_product(canvas((500, 300, 1000, 1650)))       # người mẫu bị cắt chân ở mép khung
    assert not_product(canvas((200, 0, 1500, 1800)))         # ảnh tràn viền, mất đầu
    assert not_product(canvas((600, 180, 1000, 1650)))       # người mẫu đứng: cao, hẹp
    assert not not_product(canvas((300, 180, 1400, 1630)))   # túi to có quai dài: cao nhưng rộng
    t = lambda h, m: datetime.datetime(2026, 12, 1, h, m)
    assert wait_for_slot(t(5, 59), "") is None and wait_for_slot(t(6, 0), "") == 5400
    assert wait_for_slot(t(9, 0), "") == 0 and wait_for_slot(t(9, 0), "2026-12-01") is None
    assert [price_tag(p) for p in (9999, 10000, 29999, 49999)] == ["#duoi1man", "#duoi2man", "#duoi3man", "#duoi5man"]


if __name__ == "__main__":
    selftest()
    args = sys.argv[1:]
    cfg = None if "--dry-run" in args else load_cfg()
    if args == ["getid"]:
        for u in tg(cfg, "getUpdates")["result"]:
            c = (u.get("message") or {}).get("chat", {})
            print(c.get("id"), c.get("first_name") or c.get("title"))
        sys.exit()
    # lượt hằng ngày: lịch GitHub hoặc cron-job.org gọi vào với daily=true
    scheduled = os.environ.get("GITHUB_EVENT_NAME") == "schedule" or os.environ.get("DAILY") == "true"
    if scheduled:  # mỗi đêm GitHub chạy nhiều lượt (lịch hay trễ vài tiếng); lượt hợp lệ đầu tiên gửi
        wait = wait_for_slot(jst_now(), MARK.read_text().strip() if MARK.exists() else "")
        if wait is None: print("Hôm nay đã gửi hoặc còn sớm, để lượt sau"); sys.exit()
        send_at = time.time() + wait
    deals = pick(fetch_all())
    if scheduled: MARK.write_text(jst_now().date().isoformat())  # đọc được shop rồi mới đánh dấu, lỗi 503 thì lượt sau thử lại
    if "--limit" in args: deals = deals[:int(args[args.index("--limit") + 1])]
    order = list(CATS)
    for rank, x in enumerate(deals): x["hot"] = rank < N_HOT
    # gom theo loại để danh mục và số thứ tự liền mạch (1–230 túi đeo vai, ...); trong mỗi loại rẻ → đắt
    deals.sort(key=lambda x: (order.index(x["category_m_name"]) if x["category_m_name"] in order else len(order),
                              yen(x["real_selling_price"])))
    names = [clean_name(x) for x in deals]
    translate_many(names, "en")
    translate_many(names + [l for x in deals for l in details(x["model_cd"])[1]], "vi")
    for no, x in enumerate(deals, 1):
        x["no"] = no
        x["vi"] = TR["vi"].get(clean_name(x)) or x["model_cd"]
        x["cap"] = caption(x)
    if cfg is None:
        for x in deals: print(x["cap"], "\n")
        for m in index_msgs(deals): print(m)
        print(f"Tổng: {len(deals)} mẫu")
    else:
        if scheduled: time.sleep(max(send_at - time.time(), 0))
        failed = send(cfg, [c.strip() for c in str(cfg["chat_id"]).split(",")], deals)  # nhiều người nhận: "id1,id2"
        print(f"Đã gửi {len(deals)} mẫu, lỗi {failed}")
        sys.exit(1 if failed else 0)

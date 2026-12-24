"""FatihDestek lisans sunucusu ve yonetim paneli.

- Cihaz kimligi: istemcinin gonderdigi donanim (BIOS/SMBIOS) ozeti `hw`.
- Deneme: her donanim kimligi icin bir kez; suresi ayarlardan.
- Lisans turleri: program (teknisyen baglantisi) ve bakim (gozetimsiz erisim).
- Sureler: aylik, yillik, omur boyu.
- Cevaplar Ed25519 ile imzalanir; istemci acik anahtarla dogrular.

- Makineler: programin kac bilgisayarda oldugu ve cevrimici durumu. Kayitlar hbbs
  veritabanindan (tum surumler) ve yeni surumlerin gonderdigi sayim bildiriminden gelir.

Ortam degiskenleri:
  FD_VERI   veri klasoru (varsayilan /var/lib/fatih-lisans)
  FD_HBBS   cevrimici sorgusu icin hbbs adresi, ip:port (varsayilan: bu sunucu, 21115)
"""
import base64
import calendar
import datetime as dt
import hashlib
import hmac
import html
import json
import os
import pathlib
import secrets
import socket
import sqlite3
import threading
import time
import urllib.request

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

VERI = pathlib.Path(os.environ.get("FD_VERI", "/var/lib/fatih-lisans"))
VERI.mkdir(parents=True, exist_ok=True)
DB = VERI / "lisans.db"
IMZA_ANAHTARI = VERI / "imza.key"
OTURUM_SIRRI = VERI / "oturum.key"
CEVAP_GECERLILIK_SN = 3 * 24 * 3600  # internet yoksa istemci bu kadar sure son cevabi kullanir
OTURUM_SURESI_SN = 12 * 3600
TUR_ADI = {"program": "Program (teknisyen)", "bakim": "Bakım (gözetimsiz erişim)"}
SURE_ADI = {"aylik": "Aylık", "yillik": "Yıllık", "omur": "Ömür boyu"}

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


# ---------------------------------------------------------------- veritabani
def db():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


def kurulum():
    with db() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS ayar (ad TEXT PRIMARY KEY, deger TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS cihaz (
                hw TEXT PRIMARY KEY,
                rd_id TEXT, bilgisayar TEXT, surum TEXT, ip TEXT,
                ilk INTEGER NOT NULL, son INTEGER NOT NULL,
                deneme_bas INTEGER, deneme_bit INTEGER,
                notlar TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS lisans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                hw TEXT NOT NULL REFERENCES cihaz(hw),
                tur TEXT NOT NULL CHECK (tur IN ('program','bakim')),
                sure TEXT NOT NULL CHECK (sure IN ('aylik','yillik','omur')),
                musteri TEXT NOT NULL DEFAULT '',
                bas INTEGER NOT NULL, bit INTEGER,
                iptal INTEGER NOT NULL DEFAULT 0,
                notlar TEXT DEFAULT '', olusturma INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS lisans_hw ON lisans(hw);
            CREATE TABLE IF NOT EXISTS makine (
                makine TEXT PRIMARY KEY,
                rd_id TEXT NOT NULL, bilgisayar TEXT DEFAULT '', isletim TEXT DEFAULT '',
                surum TEXT DEFAULT '', kurulu INTEGER, ip TEXT DEFAULT '',
                musteri TEXT NOT NULL DEFAULT '', gizli INTEGER NOT NULL DEFAULT 0,
                ilk INTEGER NOT NULL, bildirim INTEGER, gorulme INTEGER
            );
            """
        )
        c.execute("INSERT OR IGNORE INTO ayar VALUES ('deneme_gun','7')")


def ayar(ad, varsayilan=None):
    with db() as c:
        r = c.execute("SELECT deger FROM ayar WHERE ad=?", (ad,)).fetchone()
    return r["deger"] if r else varsayilan


def ayar_yaz(ad, deger):
    with db() as c:
        c.execute("INSERT INTO ayar VALUES (?,?) ON CONFLICT(ad) DO UPDATE SET deger=excluded.deger", (ad, str(deger)))


# ---------------------------------------------------------------- anahtarlar
def imza_anahtari():
    if not IMZA_ANAHTARI.exists():
        k = Ed25519PrivateKey.generate()
        IMZA_ANAHTARI.write_bytes(k.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                                  serialization.NoEncryption()))
        os.chmod(IMZA_ANAHTARI, 0o600)
    return Ed25519PrivateKey.from_private_bytes(IMZA_ANAHTARI.read_bytes())


def acik_anahtar_b64():
    pub = imza_anahtari().public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(pub).decode()


def oturum_sirri():
    if not OTURUM_SIRRI.exists():
        OTURUM_SIRRI.write_bytes(secrets.token_bytes(32))
        os.chmod(OTURUM_SIRRI, 0o600)
    return OTURUM_SIRRI.read_bytes()


def sifre_ozeti(sifre, tuz=None):
    tuz = tuz or secrets.token_bytes(16)
    oz = hashlib.scrypt(sifre.encode(), salt=tuz, n=2 ** 14, r=8, p=1)
    return base64.b64encode(tuz).decode() + "$" + base64.b64encode(oz).decode()


def sifre_dogru(sifre, kayit):
    if not kayit or "$" not in kayit:
        return False
    tuz, _ = kayit.split("$", 1)
    return hmac.compare_digest(sifre_ozeti(sifre, base64.b64decode(tuz)), kayit)


# ---------------------------------------------------------------- zaman
def simdi():
    return int(time.time())


def ay_ekle(t, ay):
    d = dt.datetime.fromtimestamp(t)
    yil, ay0 = divmod(d.month - 1 + ay, 12)
    yil += d.year
    gun = min(d.day, calendar.monthrange(yil, ay0 + 1)[1])
    return int(d.replace(year=yil, month=ay0 + 1, day=gun).timestamp())


def bitis_hesapla(bas, sure):
    return None if sure == "omur" else ay_ekle(bas, 1 if sure == "aylik" else 12)


def tarih(t):
    return "—" if not t else dt.datetime.fromtimestamp(t).strftime("%d.%m.%Y %H:%M")


# ---------------------------------------------------------------- lisans mantigi
def aktif_lisans(c, hw, tur, an):
    return c.execute(
        "SELECT * FROM lisans WHERE hw=? AND tur=? AND iptal=0 AND bas<=? AND (bit IS NULL OR bit>?) "
        "ORDER BY (bit IS NULL) DESC, bit DESC LIMIT 1", (hw, tur, an, an)).fetchone()


def durum_hesapla(hw, rd_id, bilgisayar, surum, ip, talep):
    an = simdi()
    with db() as c:
        c.execute(
            "INSERT INTO cihaz (hw,rd_id,bilgisayar,surum,ip,ilk,son) VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(hw) DO UPDATE SET rd_id=excluded.rd_id, bilgisayar=excluded.bilgisayar, "
            "surum=excluded.surum, ip=excluded.ip, son=excluded.son",
            (hw, rd_id, bilgisayar, surum, ip, an, an))
        cihaz = c.execute("SELECT * FROM cihaz WHERE hw=?", (hw,)).fetchone()

        prog = aktif_lisans(c, hw, "program", an)
        if prog:
            program = {"durum": "lisansli", "bitis": prog["bit"]}
        else:
            if cihaz["deneme_bas"] is None and talep == "program":
                gun = int(ayar("deneme_gun", "7"))
                c.execute("UPDATE cihaz SET deneme_bas=?, deneme_bit=? WHERE hw=?", (an, an + gun * 86400, hw))
                cihaz = c.execute("SELECT * FROM cihaz WHERE hw=?", (hw,)).fetchone()
            if cihaz["deneme_bas"] is None:
                program = {"durum": "yok", "bitis": None}
            elif an < cihaz["deneme_bit"]:
                program = {"durum": "deneme", "bitis": cihaz["deneme_bit"]}
            else:
                program = {"durum": "deneme_bitti", "bitis": cihaz["deneme_bit"]}

        bak = aktif_lisans(c, hw, "bakim", an)
        bakim = {"durum": "lisansli" if bak else "yok", "bitis": bak["bit"] if bak else None}
    return {"hw": hw, "program": program, "bakim": bakim, "zaman": an, "gecerli_bitis": an + CEVAP_GECERLILIK_SN}


def imzali(veri):
    govde = json.dumps(veri, separators=(",", ":"), sort_keys=True, ensure_ascii=False)
    imza = imza_anahtari().sign(govde.encode())
    return {"veri": govde, "imza": base64.b64encode(imza).decode()}


@app.post("/api/v1/kontrol")
async def kontrol(request: Request):
    try:
        g = await request.json()
    except Exception:
        return JSONResponse({"hata": "gecersiz istek"}, status_code=400)
    hw = str(g.get("hw", "")).strip().lower()
    if len(hw) != 64 or any(ch not in "0123456789abcdef" for ch in hw):
        return JSONResponse({"hata": "gecersiz cihaz kimligi"}, status_code=400)
    talep = g.get("talep") if g.get("talep") in ("program", "bakim") else None
    veri = durum_hesapla(hw, str(g.get("rd_id", ""))[:32], str(g.get("bilgisayar", ""))[:64],
                         str(g.get("surum", ""))[:32], request.client.host if request.client else "", talep)
    return imzali(veri)


@app.get("/api/v1/acik-anahtar")
def acik_anahtar():
    return {"acik_anahtar": acik_anahtar_b64()}


# ---------------------------------------------------------------- makineler
YENI_MAKINE_SINIRI = 30  # bir IP'den saatte en fazla yeni kayit
yeni_makineler = {}
cevrimici = {"zaman": 0, "idler": set()}


@app.post("/api/v1/sayim")
async def sayim(request: Request):
    try:
        g = await request.json()
        makine = str(g.get("makine", "")).lower()
        rd_id = str(g.get("rd_id", ""))
    except Exception:
        return JSONResponse({"hata": "gecersiz istek"}, status_code=400)
    if len(makine) != 64 or any(ch not in "0123456789abcdef" for ch in makine) or not 6 <= len(rd_id) <= 32:
        return JSONResponse({"hata": "gecersiz istek"}, status_code=400)
    ip, an = request.client.host if request.client else "", simdi()
    alan = [str(g.get(k) or "")[:80] for k in ("bilgisayar", "isletim", "surum")]
    with db() as c:
        if not c.execute("SELECT 1 FROM makine WHERE makine=?", (makine,)).fetchone():
            son = [t for t in yeni_makineler.get(ip, []) if t > an - 3600]
            if len(son) >= YENI_MAKINE_SINIRI:
                return JSONResponse({"hata": "cok fazla istek"}, status_code=429)
            if len(yeni_makineler) > 5000:
                yeni_makineler.clear()
            yeni_makineler[ip] = son + [an]
        c.execute(
            "INSERT INTO makine (makine,rd_id,bilgisayar,isletim,surum,kurulu,ip,ilk,bildirim,gorulme) VALUES (?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(makine) DO UPDATE SET rd_id=excluded.rd_id, bilgisayar=excluded.bilgisayar, isletim=excluded.isletim, "
            "surum=excluded.surum, kurulu=excluded.kurulu, ip=excluded.ip, bildirim=excluded.bildirim, gorulme=excluded.gorulme",
            (makine, rd_id, *alan, 1 if g.get("kurulu") else 0, ip, an, an, an))
    return {}


def hbbs_aktar(yol):
    """hbbs veritabanindaki kayitlari alir. Ayni bilgisayarin (uuid) en yeni ID'si gecerlidir."""
    k = sqlite3.connect(f"file:{yol}?mode=ro", uri=True)
    try:
        kayitlar = k.execute("SELECT id, uuid, CAST(strftime('%s', created_at) AS INTEGER), info FROM peer ORDER BY created_at").fetchall()
    finally:
        k.close()
    with db() as c:
        for rd_id, uuid, olusma, info in kayitlar:
            if not uuid:
                continue
            makine = hashlib.sha256(uuid if isinstance(uuid, bytes) else str(uuid).encode()).hexdigest()
            try:
                ip = str(json.loads(info).get("ip", "")).removeprefix("::ffff:")
            except ValueError:
                ip = ""
            c.execute(
                "INSERT INTO makine (makine,rd_id,ip,ilk) VALUES (?,?,?,?) ON CONFLICT(makine) DO UPDATE SET "
                "ilk=min(ilk,excluded.ilk), "
                "rd_id=CASE WHEN bildirim IS NULL OR excluded.ilk>bildirim THEN excluded.rd_id ELSE rd_id END, "
                "ip=CASE WHEN bildirim IS NULL THEN excluded.ip ELSE ip END",
                (makine, rd_id, ip, olusma or simdi()))
    return len(kayitlar)


def hbbs_adresi():
    if os.environ.get("FD_HBBS"):
        ad, port = os.environ["FD_HBBS"].rsplit(":", 1)
        return ad, int(port)
    # 127.0.0.1 olmaz: hbbs oradan gelen baglantiyi yonetim konsolu sayar.
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0], 21115
    finally:
        s.close()


def varint(n):
    b = b""
    while n > 127:
        b += bytes([n & 127 | 128])
        n >>= 7
    return b + bytes([n])


def pb_alan(no, veri):
    return varint(no << 3 | 2) + varint(len(veri)) + veri


def pb_oku(veri, aranan):
    i = 0

    def sayi():
        nonlocal i
        n = kay = 0
        while True:
            b = veri[i]
            i += 1
            n |= (b & 127) << kay
            kay += 7
            if b < 128:
                return n
    while i < len(veri):
        anahtar = sayi()
        if anahtar & 7 != 2:
            raise ValueError("beklenmeyen cevap")
        boy = sayi()
        if anahtar >> 3 == aranan:
            return veri[i:i + boy]
        i += boy
    return b""


def oku_tam(s, n):
    b = b""
    while len(b) < n:
        p = s.recv(n - len(b))
        if not p:
            raise ConnectionError("hbbs baglantiyi kapatti")
        b += p
    return b


def cevrimici_sor(idler):
    """RustDesk OnlineRequest: verilen ID'lerden su an sunucuya bagli olanlar."""
    acik = set()
    for i in range(0, len(idler), 200):
        grup = idler[i:i + 200]
        govde = pb_alan(23, pb_alan(1, b"panel") + b"".join(pb_alan(2, x.encode()) for x in grup))
        n = len(govde) << 2
        bas = bytes([n]) if len(govde) <= 0x3F else (n | 1).to_bytes(2, "little") if len(govde) <= 0x3FFF else (n | 2).to_bytes(3, "little")
        with socket.create_connection(hbbs_adresi(), timeout=5) as s:
            s.sendall(bas + govde)
            ilk = oku_tam(s, 1)
            boy = int.from_bytes(ilk + oku_tam(s, ilk[0] & 3), "little") >> 2
            durum = pb_oku(pb_oku(oku_tam(s, boy), 24), 1)
        acik.update(x for j, x in enumerate(grup) if j // 8 < len(durum) and durum[j // 8] >> (7 - j % 8) & 1)
    return acik


def cevrimici_dongu():
    while True:
        try:
            with db() as c:
                idler = [r["rd_id"] for r in c.execute("SELECT DISTINCT rd_id FROM makine")]
            acik = cevrimici_sor(idler)
            an = simdi()
            with db() as c:
                c.executemany("UPDATE makine SET gorulme=? WHERE rd_id=?", [(an, x) for x in acik])
            cevrimici.update(zaman=an, idler=acik)
        except Exception as hata:
            print("Cevrimici sorgusu basarisiz:", hata, flush=True)
        time.sleep(20)


@app.on_event("startup")
def dongu_baslat():
    threading.Thread(target=cevrimici_dongu, daemon=True).start()


def durum_bilgisi():
    """(acik ID'ler, bilgi guncel mi)"""
    return cevrimici["idler"], simdi() - cevrimici["zaman"] < 120


def gecen(t):
    if not t:
        return "Henüz görülmedi"
    sn = max(0, simdi() - t)
    if sn < 120:
        return "Az önce"
    for bol, ad in ((86400, "gün"), (3600, "saat"), (60, "dakika")):
        if sn >= bol:
            return f"{sn // bol} {ad} önce"


# ---------------------------------------------------------------- panel: oturum
def oturum_olustur():
    son = simdi() + OTURUM_SURESI_SN
    imza = hmac.new(oturum_sirri(), str(son).encode(), hashlib.sha256).hexdigest()
    return f"{son}.{imza}"


def oturum_gecerli(request: Request):
    deger = request.cookies.get("fd_oturum", "")
    if "." not in deger:
        return False
    son, imza = deger.split(".", 1)
    beklenen = hmac.new(oturum_sirri(), son.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(imza, beklenen) and son.isdigit() and int(son) > simdi()


def csrf(request: Request):
    return hmac.new(oturum_sirri(), (request.cookies.get("fd_oturum", "") + "csrf").encode(), hashlib.sha256).hexdigest()[:32]


def csrf_dogru(request: Request, belirtec):
    return hmac.compare_digest(csrf(request), belirtec or "")


STIL = """
body{margin:0;font-family:Segoe UI,system-ui,sans-serif;background:#1b1c1f;color:#e9e9ea}
header{background:#ffc400;color:#16171a;padding:14px 24px;display:flex;gap:24px;align-items:center;flex-wrap:wrap}
header b{font-size:20px}header a{color:#16171a;font-weight:600;text-decoration:none}
main{padding:24px;max-width:1200px;margin:auto}
h2{color:#ffc400;margin:24px 0 12px}
.kart{background:#26282c;border-radius:12px;padding:16px;margin-bottom:16px;overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{padding:8px 10px;border-bottom:1px solid #34373b;text-align:left;vertical-align:top}
th{color:#9a9da3;font-weight:600}
input,select,button,textarea{font:inherit;background:#141517;color:#e9e9ea;border:1px solid #44474d;border-radius:8px;padding:7px 9px}
button{background:#ffc400;color:#16171a;border:0;font-weight:700;cursor:pointer}
button.ikincil{background:#34373b;color:#e9e9ea}button.tehlike{background:#ff5f57;color:#fff}
form.satir{display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin:0}
.e{display:inline-block;padding:2px 8px;border-radius:99px;font-size:12px;font-weight:700}
.yesil{background:#14532d;color:#86efac}.sari{background:#713f12;color:#fde68a}.kirmizi{background:#7f1d1d;color:#fecaca}.gri{background:#34373b;color:#c4c4cc}
.kucuk{color:#9a9da3;font-size:12px}.ozet{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px}
.ozet div{background:#26282c;border-radius:12px;padding:16px}.ozet b{display:block;font-size:28px;color:#ffc400}
.nokta{display:inline-block;width:12px;height:12px;border-radius:50%;margin-right:8px;background:#6b7280;vertical-align:-1px}
.acik .nokta{background:#22c55e;box-shadow:0 0 0 3px #22c55e33}.kapali .nokta{background:#ef4444}
.acik .yazi{color:#86efac}.kapali .yazi{color:#fca5a5}.durum{white-space:nowrap;font-weight:600}
.cubuk{display:flex;gap:8px;align-items:flex-end;height:150px}.cubuk div{flex:1;display:flex;flex-direction:column;justify-content:flex-end;align-items:center;height:100%;font-size:12px;color:#9a9da3}
.cubuk i{display:block;width:70%;max-width:44px;background:#ffc400;border-radius:4px 4px 0 0;margin:4px 0}.cubuk b{color:#e9e9ea}
.suz a{color:#e9e9ea;text-decoration:none;background:#34373b;border-radius:99px;padding:6px 12px;font-size:14px}.suz a.sec{background:#ffc400;color:#16171a;font-weight:700}
.uyari{background:#713f12;color:#fde68a;padding:10px 14px;border-radius:8px;margin-bottom:12px}
"""


def sayfa(baslik, icerik, request=None):
    menu = ""
    if request is not None and oturum_gecerli(request):
        menu = ('<a href="/">Özet</a><a href="/makineler">Bilgisayarlar</a><a href="/surumler">Sürümler</a><a href="/cihazlar">Lisans ver</a><a href="/lisanslar">Lisanslar</a>'
                '<a href="/ayarlar">Ayarlar</a><a href="/cikis">Çıkış</a>')
    return HTMLResponse(
        f'<!doctype html><html lang="tr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{html.escape(baslik)} · FatihDestek Lisans</title><style>{STIL}</style></head><body>'
        f'<header><b>FatihDestek Lisans</b>{menu}</header><main>{icerik}</main></body></html>')


def girise_yonlendir():
    return RedirectResponse("/giris", status_code=303)


def e(x):
    return html.escape("" if x is None else str(x))


def rozet(durum, bitis=None):
    an = simdi()
    if durum == "lisansli":
        if bitis and bitis - an < 15 * 86400:
            return '<span class="e sari">Lisanslı · yakında bitiyor</span>'
        return '<span class="e yesil">Lisanslı</span>'
    return {"deneme": '<span class="e sari">Denemede</span>',
            "deneme_bitti": '<span class="e kirmizi">Deneme bitti</span>'}.get(durum, '<span class="e gri">Yok</span>')


# ---------------------------------------------------------------- panel: sayfalar
@app.get("/giris")
def giris_sayfasi(request: Request, hata: str = ""):
    uyari = '<div class="uyari">Şifre yanlış.</div>' if hata else ""
    return sayfa("Giriş", f'<h2>Yönetim paneli girişi</h2><div class="kart">{uyari}<form method="post" action="/giris" class="satir">'
                          '<input type="password" name="sifre" placeholder="Şifre" autofocus required>'
                          '<button>Giriş</button></form></div>', request)


@app.post("/giris")
def giris(sifre: str = Form(...)):
    time.sleep(0.5)
    if not sifre_dogru(sifre, ayar("panel_sifre")):
        return RedirectResponse("/giris?hata=1", status_code=303)
    r = RedirectResponse("/", status_code=303)
    r.set_cookie("fd_oturum", oturum_olustur(), httponly=True, secure=True, samesite="strict", max_age=OTURUM_SURESI_SN)
    return r


@app.get("/cikis")
def cikis():
    r = girise_yonlendir()
    r.delete_cookie("fd_oturum")
    return r


@app.get("/")
def ozet(request: Request):
    if not oturum_gecerli(request):
        return girise_yonlendir()
    an = simdi()
    with db() as c:
        cihaz = c.execute("SELECT COUNT(*) FROM cihaz").fetchone()[0]
        prog = c.execute("SELECT COUNT(*) FROM lisans WHERE tur='program' AND iptal=0 AND (bit IS NULL OR bit>?)", (an,)).fetchone()[0]
        bak = c.execute("SELECT COUNT(*) FROM lisans WHERE tur='bakim' AND iptal=0 AND (bit IS NULL OR bit>?)", (an,)).fetchone()[0]
        deneme = c.execute("SELECT COUNT(*) FROM cihaz WHERE deneme_bit>?", (an,)).fetchone()[0]
        yakin = c.execute(
            "SELECT l.*, c.bilgisayar, c.rd_id FROM lisans l JOIN cihaz c USING(hw) WHERE l.iptal=0 AND l.bit IS NOT NULL "
            "AND l.bit>? AND l.bit<? ORDER BY l.bit", (an, an + 15 * 86400)).fetchall()
    satirlar = "".join(
        f"<tr><td>{e(r['musteri'])}</td><td>{e(r['bilgisayar'])}<div class='kucuk'>ID {e(r['rd_id'])}</div></td>"
        f"<td>{TUR_ADI[r['tur']]}</td><td>{tarih(r['bit'])}</td></tr>" for r in yakin) or \
        "<tr><td colspan=4 class='kucuk'>15 gün içinde biten lisans yok.</td></tr>"
    with db() as c:
        m = c.execute("SELECT COUNT(*) t, SUM(ilk>?) yeni, SUM(gorulme>?) hafta, COUNT(DISTINCT NULLIF(musteri,'')) mus "
                      "FROM makine WHERE gizli=0", (an - 30 * 86400, an - 7 * 86400)).fetchone()
        idler = [r["rd_id"] for r in c.execute("SELECT rd_id FROM makine WHERE gizli=0")]
        aylar = dict(c.execute("SELECT strftime('%Y-%m', ilk, 'unixepoch', 'localtime'), COUNT(*) FROM makine WHERE gizli=0 GROUP BY 1").fetchall())
    acik, guncel = durum_bilgisi()
    acik_say = sum(x in acik for x in idler)
    d = dt.date.today()
    son12 = [(d.year + (d.month - 1 - i) // 12, (d.month - 1 - i) % 12 + 1) for i in range(11, -1, -1)]
    degerler = [aylar.get(f"{y}-{a:02d}", 0) for y, a in son12]
    tepe = max(degerler) or 1
    cubuklar = "".join(f"<div><b>{n or ''}</b><i style='height:{n / tepe * 100:.0f}px'></i>{AYLAR[a - 1]}</div>" for (y, a), n in zip(son12, degerler))
    return sayfa("Özet", f"""{'' if guncel else DURUM_UYARISI}
<h2>FatihDestek kaç bilgisayarda?</h2>
<div class="ozet"><div>Toplam bilgisayar<b>{m['t']}</b></div>
<div class="acik"><span class="nokta"></span>Şu an açık<b>{acik_say if guncel else '?'}</b></div>
<div class="kapali"><span class="nokta"></span>Şu an kapalı<b>{m['t'] - acik_say if guncel else '?'}</b></div>
<div>Son 7 günde görülen<b>{m['hafta'] or 0}</b></div><div>Son 30 günde yeni<b>{m['yeni'] or 0}</b></div>
<div>Adı girilmiş müşteri<b>{m['mus']}</b></div></div>
<h2>Aylara göre yeni bilgisayar</h2><div class="kart"><div class="cubuk">{cubuklar}</div></div>
<h2>Lisanslar</h2><div class="ozet"><div>Kayıtlı cihaz<b>{cihaz}</b></div><div>Aktif program lisansı<b>{prog}</b></div>
<div>Aktif bakım lisansı<b>{bak}</b></div><div>Denemedeki cihaz<b>{deneme}</b></div></div>
<h2>15 gün içinde bitecek lisanslar</h2><div class="kart"><table><tr><th>Müşteri</th><th>Bilgisayar</th><th>Tür</th><th>Bitiş</th></tr>{satirlar}</table></div>
""", request)


AYLAR = ["Oca", "Şub", "Mar", "Nis", "May", "Haz", "Tem", "Ağu", "Eyl", "Eki", "Kas", "Ara"]
DURUM_UYARISI = '<div class="uyari">Açık/kapalı bilgisi şu an sunucudan alınamıyor.</div>'
DURUM_JS = """<script>setInterval(async()=>{try{const y=await fetch('/makineler/durum');if(!y.ok||y.redirected)return;const v=await y.json();
document.querySelectorAll('[data-id]').forEach(h=>{const a=v.acik.includes(h.dataset.id);h.className='durum '+(v.guncel?(a?'acik':'kapali'):'');
h.querySelector('.yazi').textContent=v.guncel?(a?'Açık':'Kapalı'):'Bilinmiyor';});}catch(_){}},20000)</script>"""


@app.get("/makineler/durum")
def makineler_durum(request: Request):
    if not oturum_gecerli(request):
        return JSONResponse({}, status_code=401)
    acik, guncel = durum_bilgisi()
    return {"acik": sorted(acik), "guncel": guncel}


@app.get("/makineler")
def makineler(request: Request, ara: str = "", goster: str = ""):
    if not oturum_gecerli(request):
        return girise_yonlendir()
    t = csrf(request)
    acik, guncel = durum_bilgisi()
    with db() as c:
        q, p = "SELECT * FROM makine WHERE gizli=?", [1 if goster == "gizli" else 0]
        if ara:
            q += " AND (bilgisayar LIKE ? OR rd_id LIKE ? OR musteri LIKE ?)"
            p += [f"%{ara}%"] * 3
        liste = c.execute(q + " ORDER BY gorulme DESC, ilk DESC", p).fetchall()
    liste.sort(key=lambda r: r["rd_id"] not in acik)
    if goster in ("acik", "kapali") and guncel:
        liste = [r for r in liste if (r["rd_id"] in acik) == (goster == "acik")]
    satir = []
    for r in liste:
        a = r["rd_id"] in acik
        sinif, yazi = (("acik", "Açık") if a else ("kapali", "Kapalı")) if guncel else ("", "Bilinmiyor")
        tur = "Eski sürüm" if r["bildirim"] is None else "Kurulu" if r["kurulu"] else "Kurulmadan açılmış"
        satir.append(f"""<tr><td><span class="durum {sinif}" data-id="{e(r['rd_id'])}"><span class="nokta"></span><span class="yazi">{yazi}</span></span></td>
<td><form method="post" action="/makine/kaydet" class="satir"><input type="hidden" name="t" value="{t}"><input type="hidden" name="makine" value="{r['makine']}">
<input name="musteri" value="{e(r['musteri'])}" placeholder="Müşteri adı" size="18" maxlength="80"><button class="ikincil">Kaydet</button></form></td>
<td><b>{e(r['rd_id'])}</b><div class="kucuk">{e(r['bilgisayar']) or 'Bilgisayar adı bilinmiyor'}</div></td>
<td>{tur}<div class="kucuk">{e(r['isletim'])}{' · sürüm ' + e(r['surum']) if r['surum'] else ''}</div></td>
<td class="kucuk">Son {gecen(r['gorulme'])}<br>İlk {tarih(r['ilk'])}<br>{e(r['ip'])}</td>
<td><form method="post" action="/makine/gizle"><input type="hidden" name="t" value="{t}"><input type="hidden" name="makine" value="{r['makine']}">
<button class="ikincil">{'Geri al' if r['gizli'] else 'Listeden çıkar'}</button></form></td></tr>""")
    suz = "".join(f'<a href="/makineler{"?goster=" + k if k else ""}" class="{"sec" if goster == k else ""}">{ad}</a>'
                  for k, ad in (("", "Hepsi"), ("acik", "Açık"), ("kapali", "Kapalı"), ("gizli", "Listeden çıkarılanlar")))
    tablo = "".join(satir) or "<tr><td colspan=6 class='kucuk'>Burada bilgisayar yok.</td></tr>"
    return sayfa("Bilgisayarlar", f"""<h2>Bilgisayarlar ({len(liste)})</h2>{'' if guncel else DURUM_UYARISI}
<div class="satir suz" style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px">{suz}</div>
<form class="satir" method="get"><input name="ara" value="{e(ara)}" placeholder="Müşteri, ID, bilgisayar adı…" size="30"><button class="ikincil">Ara</button></form>
<div class="kart" style="margin-top:12px"><table><tr><th>Durum</th><th>Müşteri</th><th>ID</th><th>Program</th><th>Görülme</th><th></th></tr>{tablo}</table></div>{DURUM_JS}""", request)


DEPO = "ahmetfatihbedir/rustdesk"
SURUM_ADI = {"fatih-sabit-id": "Müşteri sürümü (ID sabitlemeli)", "fatih-destek": "Eski sürüm"}
surum_onbellek = {"zaman": 0, "liste": []}


def surumleri_al():
    """GitHub'daki yayinlar, en yeni dosyasi olan basta. (liste, guncel mi)"""
    if simdi() - surum_onbellek["zaman"] < 600:
        return surum_onbellek["liste"], True
    try:
        istek = urllib.request.Request(f"https://api.github.com/repos/{DEPO}/releases?per_page=30",
                                       headers={"User-Agent": "FatihDestek-Panel", "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(istek, timeout=8) as cevap:
            yayinlar = json.load(cevap)
        liste = []
        for y in yayinlar:
            dosyalar = [(d["name"], d["size"], d["updated_at"], d["browser_download_url"]) for d in y.get("assets", [])
                        if d["name"].lower().endswith((".exe", ".apk", ".msi"))
                        and d["browser_download_url"].startswith(f"https://github.com/{DEPO}/")]
            if dosyalar and not y.get("draft"):
                liste.append({"etiket": y["tag_name"], "tarih": max(d[2] for d in dosyalar),
                              "dosyalar": sorted(dosyalar, key=lambda d: (not d[0].endswith(".exe"), d[0]))})
        liste.sort(key=lambda y: y["tarih"], reverse=True)
        surum_onbellek.update(zaman=simdi(), liste=liste)
        return liste, True
    except Exception as hata:
        print("Surumler alinamadi:", hata, flush=True)
        return surum_onbellek["liste"], False


@app.get("/surumler")
def surumler(request: Request):
    if not oturum_gecerli(request):
        return girise_yonlendir()
    liste, guncel = surumleri_al()
    with db() as c:
        dagilim = c.execute("SELECT CASE WHEN bildirim IS NULL THEN '' ELSE surum END s, COUNT(*) n FROM makine "
                            "WHERE gizli=0 GROUP BY 1 ORDER BY 1 DESC").fetchall()
    kart = []
    for i, y in enumerate(liste):
        t = tarih(int(dt.datetime.fromisoformat(y["tarih"].replace("Z", "+00:00")).timestamp()))
        satir = "".join(
            f"<tr><td><b>{e(ad)}</b><div class='kucuk'>{'Windows' if ad.lower().endswith(('.exe', '.msi')) else 'Android, eski telefonlar' if '32bit' in ad else 'Android'}"
            f" · {boy / 1048576:.0f} MB</div></td><td><a href='{e(adres)}'><button type='button'>İndir</button></a></td></tr>"
            for ad, boy, _, adres in y["dosyalar"])
        baslik = e(SURUM_ADI.get(y["etiket"], y["etiket"])) + (" · en yeni" if i == 0 else "")
        kart.append(f"<h2>{baslik}</h2><div class='kart'><div class='kucuk'>Yayın tarihi {t}</div><table>{satir}</table></div>")
    dag = "".join(f"<div>{'Sürüm ' + e(d['s']) + ' (yeni)' if d['s'] else 'Eski sürüm'}<b>{d['n']}</b></div>" for d in dagilim)
    uyari = "" if guncel else '<div class="uyari">Sürüm listesi şu an GitHub\'dan alınamıyor.</div>'
    return sayfa("Sürümler", f"""{uyari}<div class="kart">Müşteriye göndereceğiniz indirme sayfası: <a href="/indir" style="color:#ffd75a">{e(str(request.url.replace(path='/indir', query='')))}</a></div>
<h2>Bilgisayarlarda hangi sürüm var?</h2><div class="ozet">{dag}</div>
{''.join(kart) or '<div class="kart">Yayınlanmış sürüm yok.</div>'}""", request)


MUSTERI_SURUMU = "fatih-sabit-id"
INDIR_DOSYA = {"windows": "FatihDestek.exe", "android": "FatihDestek.apk", "android-eski": "FatihDestek-32bit.apk"}


@app.get("/indir/{tur}")
def indir_dosya(tur: str):
    if tur not in INDIR_DOSYA:
        return RedirectResponse("/indir", status_code=303)
    return RedirectResponse(f"https://github.com/{DEPO}/releases/download/{MUSTERI_SURUMU}/{INDIR_DOSYA[tur]}", status_code=302)


@app.get("/indir")
def indir():
    return HTMLResponse("""<!doctype html><html lang="tr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>FatihDestek İndir</title>
<style>*{box-sizing:border-box}body{margin:0;background:#1b1d20;color:#e9e9ea;font:17px/1.5 system-ui,sans-serif;min-height:100vh;display:flex;flex-direction:column}
main{flex:1;max-width:560px;width:100%;margin:0 auto;padding:48px 20px;text-align:center}h1{color:#ffc400;font-size:38px;margin:0 0 8px}
.buyuk{display:block;background:#ffc400;color:#16171a;font-weight:700;font-size:21px;text-decoration:none;border-radius:12px;padding:18px;margin:28px 0 12px}
.buyuk:focus-visible,.ikinci a:focus-visible{outline:3px solid #fff;outline-offset:3px}.ikinci a{color:#ffd75a}.ikinci{font-size:15px}
ol{text-align:left;background:#26282c;border-radius:12px;padding:20px 20px 20px 42px;margin:32px 0 0}li+li{margin-top:8px}
.not{text-align:left;font-size:14px;color:#b9bcc2;margin:20px 0 0}footer{background:#26282c;padding:20px;text-align:center;font-size:15px}footer a{color:#ffd75a}</style></head><body><main>
<h1>FatihDestek</h1><p>Uzaktan bilgisayar desteği</p>
<a class="buyuk" href="/indir/windows">Windows için indir</a>
<p class="ikinci"><a href="/indir/android">Android için indir</a> · <a href="/indir/android-eski">Eski Android telefonlar</a></p>
<ol><li>İnen FatihDestek.exe dosyasını açın.</li><li>Ekrandaki ID ve parolayı size destek veren kişiye söyleyin.</li>
<li>Aramadığınız, tanımadığınız kimseye ID ve parola vermeyin.</li></ol>
<p class="not"><b>Bilgilendirme:</b> Program çalışırken bilgisayarınızın adını, Windows sürümünü, FatihDestek ID'sini, IP adresini, program sürümünü ve açık olup olmadığını Fatih Bilgisayar'ın sunucusuna bildirir. Bu bilgiler destek vermek ve kurulu bilgisayarları takip etmek için kullanılır. Kaydınızın silinmesi için bizi arayın.</p></main>
<footer><b>Fatih Bilgisayar ve Güvenlik Sistemleri</b><br>Tel / WhatsApp: <a href="tel:+905071445656">0507 144 5656</a><br>
Cumhuriyet Mah. Atatürk Cad. No:27/A, Reyhanlı / Hatay</footer></body></html>""")


@app.post("/makine/kaydet")
def makine_kaydet(request: Request, t: str = Form(""), makine: str = Form(...), musteri: str = Form("")):
    if not oturum_gecerli(request) or not csrf_dogru(request, t):
        return girise_yonlendir()
    with db() as c:
        c.execute("UPDATE makine SET musteri=? WHERE makine=?", (musteri.strip()[:80], makine))
    return RedirectResponse("/makineler", status_code=303)


@app.post("/makine/gizle")
def makine_gizle(request: Request, t: str = Form(""), makine: str = Form(...)):
    if not oturum_gecerli(request) or not csrf_dogru(request, t):
        return girise_yonlendir()
    with db() as c:
        c.execute("UPDATE makine SET gizli=1-gizli WHERE makine=?", (makine,))
    return RedirectResponse("/makineler", status_code=303)


@app.get("/cihazlar")
def cihazlar(request: Request, ara: str = ""):
    if not oturum_gecerli(request):
        return girise_yonlendir()
    an = simdi()
    t = csrf(request)
    with db() as c:
        q = "SELECT * FROM cihaz"
        p = ()
        if ara:
            q += " WHERE bilgisayar LIKE ? OR rd_id LIKE ? OR hw LIKE ? OR notlar LIKE ?"
            p = (f"%{ara}%",) * 4
        liste = c.execute(q + " ORDER BY son DESC LIMIT 500", p).fetchall()
        satir = []
        for d in liste:
            prog = aktif_lisans(c, d["hw"], "program", an)
            bak = aktif_lisans(c, d["hw"], "bakim", an)
            if prog:
                pd = rozet("lisansli", prog["bit"])
            elif d["deneme_bas"] is None:
                pd = rozet("yok")
            else:
                pd = rozet("deneme" if an < d["deneme_bit"] else "deneme_bitti") + f"<div class='kucuk'>{tarih(d['deneme_bit'])}</div>"
            bd = rozet("lisansli", bak["bit"]) if bak else rozet("yok")
            satir.append(f"""<tr>
<td><b>{e(d['bilgisayar']) or '—'}</b><div class="kucuk">ID {e(d['rd_id'])} · sürüm {e(d['surum'])}</div>
<div class="kucuk" title="{e(d['hw'])}">Donanım {e(d['hw'][:12])}…</div><div class="kucuk">{e(d['notlar'])}</div></td>
<td>{pd}</td><td>{bd}</td><td class="kucuk">İlk {tarih(d['ilk'])}<br>Son {tarih(d['son'])}<br>{e(d['ip'])}</td>
<td><form method="post" action="/lisans/ekle" class="satir"><input type="hidden" name="t" value="{t}"><input type="hidden" name="hw" value="{e(d['hw'])}">
<select name="tur"><option value="program">Program</option><option value="bakim">Bakım</option></select>
<select name="sure"><option value="aylik">Aylık</option><option value="yillik">Yıllık</option><option value="omur">Ömür boyu</option></select>
<input name="musteri" placeholder="Müşteri adı" size="14"><button>Lisans ver</button></form>
<form method="post" action="/cihaz/deneme-sifirla" class="satir" style="margin-top:6px"><input type="hidden" name="t" value="{t}">
<input type="hidden" name="hw" value="{e(d['hw'])}"><button class="ikincil" title="Bu cihaza yeniden deneme hakkı verir">Denemeyi sıfırla</button></form>
<form method="post" action="/cihaz/not" class="satir" style="margin-top:6px"><input type="hidden" name="t" value="{t}">
<input type="hidden" name="hw" value="{e(d['hw'])}"><input name="notlar" value="{e(d['notlar'])}" placeholder="Not" size="16"><button class="ikincil">Kaydet</button></form>
</td></tr>""")
    tablo = "".join(satir) or "<tr><td colspan=5 class='kucuk'>Henüz cihaz yok. FatihDestek ilk açıldığında burada görünür.</td></tr>"
    return sayfa("Cihazlar", f"""<h2>Cihazlar</h2>
<form class="satir" method="get"><input name="ara" value="{e(ara)}" placeholder="Bilgisayar adı, ID, not…" size="30"><button class="ikincil">Ara</button></form>
<div class="kart" style="margin-top:12px"><table><tr><th>Bilgisayar</th><th>Program</th><th>Bakım</th><th>Görülme</th><th>İşlem</th></tr>{tablo}</table></div>""", request)


@app.get("/lisanslar")
def lisanslar(request: Request):
    if not oturum_gecerli(request):
        return girise_yonlendir()
    an = simdi()
    t = csrf(request)
    with db() as c:
        liste = c.execute("SELECT l.*, c.bilgisayar, c.rd_id FROM lisans l JOIN cihaz c USING(hw) ORDER BY l.olusturma DESC LIMIT 1000").fetchall()
    satir = []
    for r in liste:
        if r["iptal"]:
            d = '<span class="e gri">İptal</span>'
        elif r["bit"] is not None and r["bit"] <= an:
            d = '<span class="e kirmizi">Süresi doldu</span>'
        else:
            d = rozet("lisansli", r["bit"])
        satir.append(f"""<tr><td>{e(r['musteri'])}<div class="kucuk">{e(r['notlar'])}</div></td>
<td>{e(r['bilgisayar'])}<div class="kucuk">ID {e(r['rd_id'])}</div></td><td>{TUR_ADI[r['tur']]}<div class="kucuk">{SURE_ADI[r['sure']]}</div></td>
<td class="kucuk">{tarih(r['bas'])}<br>→ {tarih(r['bit']) if r['bit'] else 'Süresiz'}</td><td>{d}</td>
<td><form method="post" action="/lisans/islem" class="satir"><input type="hidden" name="t" value="{t}"><input type="hidden" name="id" value="{r['id']}">
<button name="islem" value="ay">+1 ay</button><button name="islem" value="yil">+1 yıl</button>
<button name="islem" value="{'aktif' if r['iptal'] else 'iptal'}" class="{'ikincil' if r['iptal'] else 'tehlike'}">{'Geri al' if r['iptal'] else 'İptal'}</button></form></td></tr>""")
    tablo = "".join(satir) or "<tr><td colspan=6 class='kucuk'>Henüz lisans yok. Cihazlar sayfasından lisans verebilirsin.</td></tr>"
    return sayfa("Lisanslar", f'<h2>Lisanslar</h2><div class="kart"><table><tr><th>Müşteri</th><th>Bilgisayar</th><th>Tür</th><th>Süre</th><th>Durum</th><th>İşlem</th></tr>{tablo}</table></div>', request)


@app.post("/lisans/ekle")
def lisans_ekle(request: Request, t: str = Form(""), hw: str = Form(...), tur: str = Form(...), sure: str = Form(...), musteri: str = Form("")):
    if not oturum_gecerli(request) or not csrf_dogru(request, t):
        return girise_yonlendir()
    if tur not in TUR_ADI or sure not in SURE_ADI:
        return RedirectResponse("/cihazlar", status_code=303)
    an = simdi()
    with db() as c:
        if not c.execute("SELECT 1 FROM cihaz WHERE hw=?", (hw,)).fetchone():
            return RedirectResponse("/cihazlar", status_code=303)
        mevcut = aktif_lisans(c, hw, tur, an)
        bas = mevcut["bit"] if mevcut and mevcut["bit"] else an  # aktif lisans varsa ardina eklenir
        if mevcut and mevcut["bit"] is None:
            return RedirectResponse("/lisanslar", status_code=303)
        c.execute("INSERT INTO lisans (hw,tur,sure,musteri,bas,bit,olusturma) VALUES (?,?,?,?,?,?,?)",
                  (hw, tur, sure, musteri.strip()[:80], bas, bitis_hesapla(bas, sure), an))
    return RedirectResponse("/lisanslar", status_code=303)


@app.post("/lisans/islem")
def lisans_islem(request: Request, t: str = Form(""), id: int = Form(...), islem: str = Form(...)):
    if not oturum_gecerli(request) or not csrf_dogru(request, t):
        return girise_yonlendir()
    an = simdi()
    with db() as c:
        r = c.execute("SELECT * FROM lisans WHERE id=?", (id,)).fetchone()
        if r:
            if islem in ("ay", "yil") and r["bit"] is not None:
                temel = max(r["bit"], an)
                c.execute("UPDATE lisans SET bit=?, iptal=0 WHERE id=?", (ay_ekle(temel, 1 if islem == "ay" else 12), id))
            elif islem == "iptal":
                c.execute("UPDATE lisans SET iptal=1 WHERE id=?", (id,))
            elif islem == "aktif":
                c.execute("UPDATE lisans SET iptal=0 WHERE id=?", (id,))
    return RedirectResponse("/lisanslar", status_code=303)


@app.post("/cihaz/deneme-sifirla")
def deneme_sifirla(request: Request, t: str = Form(""), hw: str = Form(...)):
    if not oturum_gecerli(request) or not csrf_dogru(request, t):
        return girise_yonlendir()
    with db() as c:
        c.execute("UPDATE cihaz SET deneme_bas=NULL, deneme_bit=NULL WHERE hw=?", (hw,))
    return RedirectResponse("/cihazlar", status_code=303)


@app.post("/cihaz/not")
def cihaz_not(request: Request, t: str = Form(""), hw: str = Form(...), notlar: str = Form("")):
    if not oturum_gecerli(request) or not csrf_dogru(request, t):
        return girise_yonlendir()
    with db() as c:
        c.execute("UPDATE cihaz SET notlar=? WHERE hw=?", (notlar.strip()[:200], hw))
    return RedirectResponse("/cihazlar", status_code=303)


@app.get("/ayarlar")
def ayarlar(request: Request, ok: str = ""):
    if not oturum_gecerli(request):
        return girise_yonlendir()
    t = csrf(request)
    bilgi = '<div class="uyari">Kaydedildi.</div>' if ok else ""
    return sayfa("Ayarlar", f"""<h2>Ayarlar</h2>{bilgi}
<div class="kart"><form method="post" action="/ayarlar" class="satir"><input type="hidden" name="t" value="{t}">
Deneme süresi <input type="number" name="deneme_gun" min="1" max="90" value="{e(ayar('deneme_gun','7'))}" style="width:80px"> gün
<button>Kaydet</button></form><div class="kucuk" style="margin-top:8px">Yeni başlayan denemelere uygulanır. Her bilgisayar yalnızca bir kez deneme alabilir.</div></div>
<div class="kart"><form method="post" action="/ayarlar/sifre" class="satir"><input type="hidden" name="t" value="{t}">
<input type="password" name="eski" placeholder="Mevcut şifre" required><input type="password" name="yeni" placeholder="Yeni şifre (en az 10)" minlength="10" required>
<button>Şifreyi değiştir</button></form></div>
<div class="kart kucuk">İmza açık anahtarı (programa gömülü olan): <code>{acik_anahtar_b64()}</code></div>""", request)


@app.post("/ayarlar")
def ayarlar_kaydet(request: Request, t: str = Form(""), deneme_gun: int = Form(...)):
    if not oturum_gecerli(request) or not csrf_dogru(request, t):
        return girise_yonlendir()
    ayar_yaz("deneme_gun", max(1, min(90, deneme_gun)))
    return RedirectResponse("/ayarlar?ok=1", status_code=303)


@app.post("/ayarlar/sifre")
def sifre_degistir(request: Request, t: str = Form(""), eski: str = Form(...), yeni: str = Form(...)):
    if not oturum_gecerli(request) or not csrf_dogru(request, t):
        return girise_yonlendir()
    if not sifre_dogru(eski, ayar("panel_sifre")) or len(yeni) < 10:
        return RedirectResponse("/ayarlar", status_code=303)
    ayar_yaz("panel_sifre", sifre_ozeti(yeni))
    return RedirectResponse("/ayarlar?ok=1", status_code=303)


kurulum()

if __name__ == "__main__":
    import sys
    if len(sys.argv) >= 2 and sys.argv[1] == "sifre-belirle":
        ayar_yaz("panel_sifre", sifre_ozeti(sys.argv[2]))
        print("Panel sifresi ayarlandi")
    elif len(sys.argv) >= 2 and sys.argv[1] == "acik-anahtar":
        print(acik_anahtar_b64())
    elif len(sys.argv) >= 3 and sys.argv[1] == "hbbs-aktar":
        print(hbbs_aktar(sys.argv[2]), "kayit okundu")

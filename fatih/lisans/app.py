"""FatihDestek lisans sunucusu ve yonetim paneli.

- Cihaz kimligi: istemcinin gonderdigi donanim (BIOS/SMBIOS) ozeti `hw`.
- Deneme: her donanim kimligi icin bir kez; suresi ayarlardan.
- Lisans turleri: program (teknisyen baglantisi) ve bakim (gozetimsiz erisim).
- Sureler: aylik, yillik, omur boyu.
- Cevaplar Ed25519 ile imzalanir; istemci acik anahtarla dogrular.

Ortam degiskenleri:
  FD_VERI   veri klasoru (varsayilan /var/lib/fatih-lisans)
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
import sqlite3
import time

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
.uyari{background:#713f12;color:#fde68a;padding:10px 14px;border-radius:8px;margin-bottom:12px}
"""


def sayfa(baslik, icerik, request=None):
    menu = ""
    if request is not None and oturum_gecerli(request):
        menu = ('<a href="/">Özet</a><a href="/cihazlar">Cihazlar</a><a href="/lisanslar">Lisanslar</a>'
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
    return sayfa("Özet", f"""
<div class="ozet"><div>Kayıtlı cihaz<b>{cihaz}</b></div><div>Aktif program lisansı<b>{prog}</b></div>
<div>Aktif bakım lisansı<b>{bak}</b></div><div>Denemedeki cihaz<b>{deneme}</b></div></div>
<h2>15 gün içinde bitecek lisanslar</h2><div class="kart"><table><tr><th>Müşteri</th><th>Bilgisayar</th><th>Tür</th><th>Bitiş</th></tr>{satirlar}</table></div>
""", request)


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

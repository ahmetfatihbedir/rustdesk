"""Fatih Destek: sunucu adresi, anahtar ve uygulama adini derleme oncesi isler.

Sunucu adresi fatih/sunucu.txt, acik anahtar fatih/anahtar.txt dosyasindan okunur.
FATIH_SERVER / FATIH_KEY ortam degiskenleri (GitHub secret) varsa onlar onceliklidir.
"""
import os
import pathlib
import re
import socket
import sys

APP_NAME = "FatihDestek"

def ayar(env, dosya):
    deger = os.environ.get(env, "").strip()
    if not deger:
        f = pathlib.Path("fatih") / dosya
        deger = f.read_text(encoding="utf-8").strip() if f.exists() else ""
    if not deger:
        sys.exit(f"HATA: {env} / fatih/{dosya} bos.")
    return deger


server = ayar("FATIH_SERVER", "sunucu.txt")
key = ayar("FATIH_KEY", "anahtar.txt")

path = pathlib.Path("libs/hbb_common/src/config.rs")
src = path.read_text(encoding="utf-8")

replacements = [
    ('APP_NAME: RwLock<String> = RwLock::new("RustDesk".to_owned());',
     f'APP_NAME: RwLock<String> = RwLock::new("{APP_NAME}".to_owned());'),
    ('pub const RENDEZVOUS_SERVERS: &[&str] = &["rs-ny.rustdesk.com"];',
     f'pub const RENDEZVOUS_SERVERS: &[&str] = &["{server}"];'),
    ('pub const RS_PUB_KEY: &str = "OeVuKk5nlHiXp+APNn0Y3pC1Iwpwn44JGqrQCsWqmBw=";',
     f'pub const RS_PUB_KEY: &str = "{key}";'),
]
for old, new in replacements:
    if src.count(old) != 1:
        sys.exit(f"HATA: beklenen satir bulunamadi: {old}")
    src = src.replace(old, new)

path.write_text(src, encoding="utf-8")
print(f"Marka uygulandi: {APP_NAME} -> {server}")

# Windows kurulum duzeltmesi: paketten cikan rustdesk.exe, kurulum klasorunde
# {APP_NAME}.exe adina tasinir. (Orijinal RustDesk'te iki isim ayni oldugu icin
# bu adim yoktu; marka degisince "FatihDestek.exe bulunamiyor" hatasi veriyordu.)
win = pathlib.Path("src/platform/windows.rs")
wsrc = win.read_text(encoding="utf-8")
win_replacements = [
    ('md \\"{path}\\"\n{copy_exe}\n',
     'md \\"{path}\\"\n{copy_exe}\n{rename_exe}\n'),
    ('        copy_exe = copy_exe_cmd(&src_exe, &exe, &path)?,\n        import_config = get_import_config(&exe),',
     '        copy_exe = copy_exe_cmd(&src_exe, &exe, &path)?,\n        rename_exe = rename_exe_cmd(&src_exe, &path)?,\n        import_config = get_import_config(&exe),'),
]
for old, new in win_replacements:
    if wsrc.count(old) != 1:
        sys.exit(f"HATA: windows.rs icinde beklenen satir bulunamadi: {old!r}")
    wsrc = wsrc.replace(old, new)
win.write_text(wsrc, encoding="utf-8")
print("Windows kurulum duzeltmesi uygulandi")

# Android: orijinal RustDesk (com.carriez.flutter_hbb) ile cakismasin diye ayri paket kimligi.
gradle = pathlib.Path("flutter/android/app/build.gradle")
gsrc = gradle.read_text(encoding="utf-8")
old = 'applicationId "com.carriez.flutter_hbb"'
if gsrc.count(old) != 1:
    sys.exit(f"HATA: build.gradle icinde beklenen satir bulunamadi: {old}")
gradle.write_text(gsrc.replace(old, 'applicationId "com.fatihbilgisayar.destek"'), encoding="utf-8")
print("Android paket kimligi: com.fatihbilgisayar.destek")

# Baglanti her zaman aktarma sunucusu (hbbr) uzerinden: dogrudan baglanti bazi
# modem/operatorlerde belli araliklarla "os error 10054" ile kopuyordu.
cl = pathlib.Path("src/client.rs")
csrc = cl.read_text(encoding="utf-8")
old = "        self.policy_relay = self.peer_relay || Config::is_proxy();"
if csrc.count(old) != 1:
    sys.exit(f"HATA: client.rs icinde beklenen satir bulunamadi: {old}")
cl.write_text(csrc.replace(old, "        self.peer_relay = true;\n" + old), encoding="utf-8")
print("Her zaman aktarmali baglanti acik")

# Android: sadece uzaktaki PC'ye baglanan istemci (telefon uzaktan kontrol edilemez).
# Erisilebilirlik hizmeti ve ekran yakalama izinleri kaldirilir; bankalar bu
# yetkilere sahip uygulamalari "uzaktan erisim araci" sayip girisi engelliyordu.
ffi = pathlib.Path("src/flutter_ffi.rs")
fsrc = ffi.read_text(encoding="utf-8")
old = "    SyncReturn(config::is_outgoing_only())"
if fsrc.count(old) != 1:
    sys.exit(f"HATA: flutter_ffi.rs icinde beklenen satir bulunamadi: {old}")
ffi.write_text(fsrc.replace(old, '    SyncReturn(cfg!(target_os = "android") || config::is_outgoing_only())'), encoding="utf-8")

man = pathlib.Path("flutter/android/app/src/main/AndroidManifest.xml")
msrc = man.read_text(encoding="utf-8")
input_service = re.search(r'\n\s*<service\s+android:name="\.InputService".*?</service>', msrc, re.S)
if not input_service:
    sys.exit("HATA: AndroidManifest.xml icinde InputService bulunamadi")
msrc = msrc.replace(input_service.group(0), "")
for perm in ["FOREGROUND_SERVICE_MEDIA_PROJECTION", "FOREGROUND_SERVICE_MICROPHONE",
             "RECORD_AUDIO", "SYSTEM_ALERT_WINDOW"]:
    line = f'    <uses-permission android:name="android.permission.{perm}" />\n'
    if msrc.count(line) != 1:
        sys.exit(f"HATA: AndroidManifest.xml icinde izin satiri bulunamadi: {perm}")
    msrc = msrc.replace(line, "")
old = 'android:foregroundServiceType="specialUse|mediaProjection|microphone"'
if msrc.count(old) != 1:
    sys.exit("HATA: MainService foregroundServiceType bulunamadi")
msrc = msrc.replace(old, 'android:foregroundServiceType="specialUse"')
man.write_text(msrc, encoding="utf-8")
print("Android: sadece giden baglanti (erisilebilirlik ve ekran yakalama kaldirildi)")

# Sabit ID: IDSabitle.bat ile sabitlenen bilgisayarda ID hicbir yoldan degismez.
# Kayit yoksa davranis aynidir.
pathlib.Path("libs/hbb_common/src/sabit_id.rs").write_text(
    pathlib.Path("fatih/sabit_id.rs").read_text(encoding="utf-8"), encoding="utf-8")
sabit_id = {
    "libs/hbb_common/src/lib.rs": [
        ("pub mod config;\n", "pub mod config;\npub mod sabit_id;\n"),
    ],
    "libs/hbb_common/src/config.rs": [
        ("                    log::error!(\"Failed to generate new id\");\n                }\n            }\n        }\n",
         "                    log::error!(\"Failed to generate new id\");\n                }\n            }\n        }\n"
         "        if let Some(id) = crate::sabit_id::id() {\n"
         "            if config.id != id {\n"
         "                config.id = id;\n"
         "                store = true;\n"
         "            }\n"
         "        }\n"),
        ("    pub fn set_id(id: &str) {\n",
         "    pub fn set_id(id: &str) {\n"
         "        if crate::sabit_id::id().map_or(false, |sabit| sabit != id) {\n"
         "            log::warn!(\"ID sabit, degistirilmedi\");\n"
         "            return;\n"
         "        }\n"),
    ],
    "src/rendezvous_mediator.rs": [
        ("        let uuid = hbb_common::get_uuid();\n        let id = Config::get_id();\n",
         "        let uuid = hbb_common::sabit_id::uuid().unwrap_or_else(hbb_common::get_uuid);\n"
         "        let id = Config::get_id();\n"),
        # Hemen yeniden kayit denenirse sunucuyla sonsuz dongu olur; normal zamanlayici tekrar dener.
        ("    async fn handle_uuid_mismatch(&mut self, socket: Sink<'_>) -> ResultType<()> {\n",
         "    async fn handle_uuid_mismatch(&mut self, socket: Sink<'_>) -> ResultType<()> {\n"
         "        if hbb_common::sabit_id::id().is_some() {\n"
         "            log::warn!(\"UUID_MISMATCH received from {}, ID sabit\", self.host);\n"
         "            Config::set_key_confirmed(false);\n"
         "            return Ok(());\n"
         "        }\n"),
    ],
    "src/ui_interface.rs": [
        ("pub async fn change_id_shared_(id: String, old_id: String) -> &'static str {\n",
         "pub async fn change_id_shared_(id: String, old_id: String) -> &'static str {\n"
         "    if hbb_common::sabit_id::id().is_some() {\n"
         "        return \"Bu bilgisayarın ID'si sabitlenmiş\";\n"
         "    }\n"),
    ],
}
for dosya, degisiklikler in sabit_id.items():
    f = pathlib.Path(dosya)
    metin = f.read_text(encoding="utf-8")
    for old, new in degisiklikler:
        if metin.count(old) != 1:
            sys.exit(f"HATA: {dosya} icinde beklenen satir bulunamadi ({metin.count(old)}): {old!r}")
        metin = metin.replace(old, new)
    f.write_text(metin, encoding="utf-8")
print("Sabit ID destegi eklendi")

# Sayim: program 10 dakikada bir yonetim paneline "bu bilgisayardayim" der.
# Panel adresi kur.sh ile ayni kurala gore sunucu IP'sinden cikar; FATIH_PANEL varsa o kullanilir.
panel = os.environ.get("FATIH_PANEL", "").strip().rstrip("/")
if not panel:
    ip = socket.gethostbyname(server.rsplit(":", 1)[0] if server.count(":") == 1 else server)
    panel = f"https://{ip.replace('.', '-')}.sslip.io"
sayim = pathlib.Path("fatih/sayim.rs").read_text(encoding="utf-8")
pathlib.Path("src/fatih_sayim.rs").write_text(sayim.replace("@PANEL@", panel), encoding="utf-8")
for dosya, old, new in [
    ("src/lib.rs", "mod hbbs_http;\n",
     "mod hbbs_http;\n#[cfg(not(any(target_os = \"android\", target_os = \"ios\")))]\nmod fatih_sayim;\n"),
    ("src/hbbs_http/sync.rs", "    std::thread::spawn(move || start_hbbs_sync_async());\n",
     "    std::thread::spawn(move || start_hbbs_sync_async());\n"
     "    #[cfg(not(any(target_os = \"android\", target_os = \"ios\")))]\n"
     "    crate::fatih_sayim::baslat();\n"),
]:
    f = pathlib.Path(dosya)
    metin = f.read_text(encoding="utf-8")
    if metin.count(old) != 1:
        sys.exit(f"HATA: {dosya} icinde beklenen satir bulunamadi: {old!r}")
    f.write_text(metin.replace(old, new), encoding="utf-8")
print("Sayim bildirimi eklendi")

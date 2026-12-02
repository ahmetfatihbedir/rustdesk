"""Fatih Destek: sunucu adresi, anahtar ve uygulama adini derleme oncesi isler.

Sunucu adresi fatih/sunucu.txt, acik anahtar fatih/anahtar.txt dosyasindan okunur.
FATIH_SERVER / FATIH_KEY ortam degiskenleri (GitHub secret) varsa onlar onceliklidir.
"""
import os
import pathlib
import re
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

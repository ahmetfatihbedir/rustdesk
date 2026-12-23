#!/bin/bash
# FatihDestek lisans sunucusu kurulumu (Ubuntu 22.04, RustDesk sunucusunun yaninda).
# Kullanim: curl -fsSL <bu dosyanin raw adresi> | sudo bash
set -euo pipefail
KAYNAK="https://raw.githubusercontent.com/ahmetfatihbedir/rustdesk/fatih-sabit-id/fatih/lisans"
UYG=/opt/fatih-lisans
VERI=/var/lib/fatih-lisans
export DEBIAN_FRONTEND=noninteractive

echo "==> Paketler"
apt-get update -y -q
apt-get install -y -q python3-venv curl

echo "==> Uygulama"
mkdir -p "$UYG" "$VERI"
curl -fsSL "$KAYNAK/app.py" -o "$UYG/app.py"
if [ ! -d "$UYG/venv" ]; then python3 -m venv "$UYG/venv"; fi
"$UYG/venv/bin/pip" install -q --upgrade pip
"$UYG/venv/bin/pip" install -q "fastapi==0.115.*" "uvicorn==0.32.*" "python-multipart==0.0.*" "cryptography>=42"
id fatihlisans >/dev/null 2>&1 || useradd --system --home "$VERI" --shell /usr/sbin/nologin fatihlisans
chown -R fatihlisans:fatihlisans "$VERI"
chmod 700 "$VERI"

cat > /etc/systemd/system/fatih-lisans.service <<EOF
[Unit]
Description=FatihDestek lisans sunucusu
After=network-online.target
[Service]
User=fatihlisans
Environment=FD_VERI=$VERI
WorkingDirectory=$UYG
ExecStart=$UYG/venv/bin/uvicorn app:app --host 127.0.0.1 --port 8090 --proxy-headers --forwarded-allow-ips 127.0.0.1
Restart=always
[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable -q fatih-lisans
systemctl restart fatih-lisans

echo "==> Bilgisayar listesi (hbbs veritabani)"
HBBS_DB=$(find / -xdev -name db_v2.sqlite3 -size +0 -printf '%T@ %p\n' 2>/dev/null | sort -rn | head -1 | cut -d' ' -f2- || true)
if [ -n "$HBBS_DB" ]; then
  echo "    $HBBS_DB"
  cat > /etc/systemd/system/fatih-makine.service <<EOF
[Unit]
Description=FatihDestek bilgisayar listesini hbbs veritabanindan alir
[Service]
Type=oneshot
Environment=FD_VERI=$VERI
WorkingDirectory=$UYG
ExecStart=$UYG/venv/bin/python app.py hbbs-aktar "$HBBS_DB"
EOF
  cat > /etc/systemd/system/fatih-makine.timer <<EOF
[Timer]
OnBootSec=1min
OnUnitActiveSec=5min
[Install]
WantedBy=timers.target
EOF
  systemctl daemon-reload
  systemctl enable -q --now fatih-makine.timer
  sleep 2
  systemctl start fatih-makine.service || echo "UYARI: liste alinamadi: journalctl -u fatih-makine"
else
  echo "UYARI: hbbs veritabani (db_v2.sqlite3) bulunamadi, eski surumler listede gorunmez."
fi

echo "==> Guvenlik duvari (80, 443)"
for p in 80 443; do
  iptables -C INPUT -p tcp --dport $p -j ACCEPT 2>/dev/null || iptables -I INPUT 1 -p tcp --dport $p -j ACCEPT
done
netfilter-persistent save >/dev/null 2>&1 || true

echo "==> HTTPS (Caddy)"
IP=$(curl -fsS https://api.ipify.org)
ALAN="$(echo "$IP" | tr . -).sslip.io"
mkdir -p "$UYG/caddy"
cat > "$UYG/caddy/Caddyfile" <<EOF
$ALAN {
    reverse_proxy 127.0.0.1:8090
}
EOF
docker rm -f fatih-caddy >/dev/null 2>&1 || true
docker run -d --name fatih-caddy --restart unless-stopped --net=host \
  -v "$UYG/caddy/Caddyfile:/etc/caddy/Caddyfile:ro" -v fatih_caddy_data:/data caddy:2 >/dev/null

echo "==> Panel sifresi"
sleep 3
cd "$UYG"
SIFRE_DURUM=$(sudo -u fatihlisans FD_VERI=$VERI "$UYG/venv/bin/python" -c "import app;print('var' if app.ayar('panel_sifre') else 'yok')")
YENI_SIFRE=""
if [ "$SIFRE_DURUM" = "yok" ]; then
  YENI_SIFRE=$("$UYG/venv/bin/python" -c "import secrets,string;print(''.join(secrets.choice(string.ascii_letters+string.digits) for _ in range(14)))")
  sudo -u fatihlisans FD_VERI=$VERI "$UYG/venv/bin/python" app.py sifre-belirle "$YENI_SIFRE" >/dev/null
fi
ACIK=$(sudo -u fatihlisans FD_VERI=$VERI "$UYG/venv/bin/python" app.py acik-anahtar)

echo
echo "================ FATIHDESTEK LISANS SUNUCUSU HAZIR ================"
echo "Panel adresi   : https://$ALAN"
if [ -n "$YENI_SIFRE" ]; then
echo "Panel sifresi  : $YENI_SIFRE   (girince Ayarlar'dan degistir)"
else
echo "Panel sifresi  : (onceden belirlenmis, degismedi)"
fi
echo "Imza anahtari  : $ACIK"
echo "==================================================================="

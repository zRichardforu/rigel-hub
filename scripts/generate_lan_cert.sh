#!/usr/bin/env bash
set -euo pipefail

# Generates an optional local CA + TLS server certificate for Rigel AI Hub private-LAN HTTPS.
# Installing `data/certs/rigel-local-ca.crt` in a phone/browser trust store enables Web Audio
# microphone capture over `https://10.77.0.1:8000` without disabling browser security.

HUB_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
CERT_DIR="${1:-$HUB_DIR/data/certs}"
AP_IP="${RIGEL_AP_IP:-10.77.0.1}"

mkdir -p "$CERT_DIR"
chmod 700 "$CERT_DIR"

CA_KEY="$CERT_DIR/rigel-local-ca.key"
CA_CRT="$CERT_DIR/rigel-local-ca.crt"
SRV_KEY="$CERT_DIR/rigel-lan.key"
SRV_CSR="$CERT_DIR/rigel-lan.csr"
SRV_CRT="$CERT_DIR/rigel-lan.crt"
EXT_CFG="$CERT_DIR/rigel-san.cnf"

if [[ ! -f "$CA_KEY" || ! -f "$CA_CRT" ]]; then
  openssl genrsa -out "$CA_KEY" 4096 2>/dev/null
  chmod 600 "$CA_KEY"
  openssl req -x509 -new -nodes -key "$CA_KEY" -sha256 -days 1825 \
    -subj "/CN=Rigel Local Hub CA/O=Rigel AI Hub" \
    -addext "basicConstraints=critical,CA:TRUE" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -out "$CA_CRT" 2>/dev/null
  chmod 644 "$CA_CRT"
fi

cat > "$EXT_CFG" <<EOF
authorityKeyIdentifier=keyid,issuer
basicConstraints=CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=DNS:localhost,DNS:rigel.local,IP:127.0.0.1,IP:${AP_IP}
EOF

openssl genrsa -out "$SRV_KEY" 2048 2>/dev/null
chmod 600 "$SRV_KEY"
openssl req -new -key "$SRV_KEY" -subj "/CN=${AP_IP}/O=Rigel AI Hub" -out "$SRV_CSR" 2>/dev/null
openssl x509 -req -in "$SRV_CSR" -CA "$CA_CRT" -CAkey "$CA_KEY" -CAcreateserial \
  -out "$SRV_CRT" -days 825 -sha256 -extfile "$EXT_CFG" 2>/dev/null
chmod 644 "$SRV_CRT"
rm -f "$SRV_CSR" "$EXT_CFG"

echo "Generated Rigel private-LAN TLS certificates under: $CERT_DIR"
echo "  Root CA (install on client devices): $CA_CRT"
echo "  Server certificate:                  $SRV_CRT"
echo "  Server key (0600):                   $SRV_KEY"
echo "Start HTTPS private-LAN server with:"
echo "  ./start.sh --private-lan --https"

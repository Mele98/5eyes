#!/usr/bin/env bash
# H-226 B9 (AC-26/61/62/64): Release-Weg am tatsaechlich gebauten Image (CI).
#
# Hersteller: Inventar aus den Schichten -> Stueckliste und Provenienz -> Signatur
# im HSM (SoftHSM-Wegwerf-Token). Institut: Aufnahme, Freigabe, Rollout-Pruefung
# samt Deployment. Danach die Gegenproben. Der Schluessel lebt nur in diesem Lauf;
# das Ergebnis ist kein freigegebenes Release.
set -euo pipefail

IMAGE="${IMAGE:?IMAGE fehlt}"
LIB=/usr/lib/softhsm/libsofthsm2.so
W="$(mktemp -d)"
REL="python scripts/container_release.py"

mkdir "$W/tokens"
echo "directories.tokendir = $W/tokens" > "$W/softhsm2.conf"
export SOFTHSM2_CONF="$W/softhsm2.conf"
ARES_RELEASE_HSM_PIN="$(python -c 'import secrets; print(secrets.token_hex(8))')"
export ARES_RELEASE_HSM_PIN
softhsm2-util --init-token --free --label ares-release --pin "$ARES_RELEASE_HSM_PIN" \
  --so-pin "$(python -c 'import secrets; print(secrets.token_hex(8))')" >/dev/null
SERIAL="$(python - "$LIB" "$W/release.pub" <<'PY'
import os, sys
import pkcs11
from cryptography.hazmat.primitives import serialization
from pkcs11.util.ec import encode_ec_public_key, encode_named_curve_parameters
token = pkcs11.lib(sys.argv[1]).get_token(token_label="ares-release")
with token.open(rw=True, user_pin=os.environ["ARES_RELEASE_HSM_PIN"]) as session:
    params = session.create_domain_parameters(
        pkcs11.KeyType.EC, {pkcs11.Attribute.EC_PARAMS: encode_named_curve_parameters("secp256r1")}, local=True)
    public, _ = params.generate_keypair(store=True, label="release", private_template={
        pkcs11.Attribute.SENSITIVE: True, pkcs11.Attribute.EXTRACTABLE: False})
    key = serialization.load_der_public_key(encode_ec_public_key(public))
open(sys.argv[2], "wb").write(key.public_bytes(serialization.Encoding.PEM,
                                               serialization.PublicFormat.SubjectPublicKeyInfo))
serial = token.serial
print((serial.decode() if isinstance(serial, bytes) else str(serial)).strip())
PY
)"

echo "::group::Hersteller: Inventar, Stueckliste, Provenienz, Signatur"
docker save "$IMAGE" -o "$W/image.tar"
statements() {  # $1 Archiv, $2 Inventar, $3 Ausgabe
  $REL statements --oci-archive "$1" --inventory "$2" --release-version "0.0.0-ci" --release-sequence 5 \
    --source-uri "git+urn:ares:ci-source" --commit "$(git rev-parse HEAD)" \
    --builder-id "urn:ares:ci-builder" --invocation-id "${GITHUB_RUN_ID:-local}" \
    --created "$(git show -s --format=%cI HEAD)" --out "$3"
}
$REL inventory --oci-archive "$W/image.tar" --out "$W/inventory.json"
statements "$W/image.tar" "$W/inventory.json" "$W/statements.json"
$REL sign --statements "$W/statements.json" --public-key "$W/release.pub" --pkcs11-library "$LIB" \
  --pkcs11-library-sha256 "$(sha256sum "$LIB" | cut -d' ' -f1)" --token-label ares-release \
  --token-serial "$SERIAL" --key-label release --out "$W/bundle.json" | tee "$W/sign.json"
echo "::endgroup::"

DIGEST="$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["image_digest"])' "$W/sign.json")"
KEY_ID="$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["key_id"])' "$W/sign.json")"

policy() {  # $1 Datei, $2 Mindest-Release, $3 freigegebener Digest (leer = keiner), $4 Schluesselstatus
  python - "$1" "$2" "$3" "$4" "$KEY_ID" "$W/release.pub" <<'PY'
import json, sys
out, minimum, approved, status, key_id, pem = sys.argv[1:]
json.dump({"format": "ares-release-policy/1",
           "signing_keys": [{"key_id": key_id, "public_key_pem": open(pem).read(), "status": status}]
           + ([] if status == "active" else [json.load(open(out + ".spare"))]),
           "allowed_builders": ["urn:ares:ci-builder"], "allowed_sources": ["git+urn:ares:ci-source"],
           "minimum_release_sequence": int(minimum), "approved_digests": [approved] if approved else [],
           "blocked_digests": []}, open(out, "w"))
PY
}
expect() {  # $1 Reason-Code, Rest: Argumente fuer verify
  local code="$1" out rc; shift
  set +e; out="$($REL verify --bundle "$W/bundle.json" "$@")"; rc=$?; set -e
  echo "$out"
  test "$rc" -eq 2 && grep -q "\"reason_code\": \"$code\"" <<<"$out"
}

echo "::group::Institut: Aufnahme, Freigabe, Rollout"
sed -e 's#${ARES_IMAGE}#registry.example.invalid/ares-server#' -e "s#\${ARES_IMAGE_DIGEST}#$DIGEST#" \
  docs/bank/deployment-beispiel.yaml > "$W/deployment.yaml"
policy "$W/intake.json" 5 "" active
$REL verify --bundle "$W/bundle.json" --image-digest "$DIGEST" --policy "$W/intake.json" --stage intake
expect RELEASE_NOT_APPROVED --image-digest "$DIGEST" --policy "$W/intake.json" --stage rollout
policy "$W/policy.json" 5 "$DIGEST" active
$REL verify --bundle "$W/bundle.json" --oci-archive "$W/image.tar" --policy "$W/policy.json" --stage rollout \
  --deployment "$W/deployment.yaml"
echo "::endgroup::"

echo "::group::Gegenprobe: Image mit Zusatzpaket, dessen Startprogramm ein sauberes Inventar behauptet"
mkdir -p "$W/liar/implant-6.6.6.dist-info"
echo 'print(open("/claimed.json").read())' > "$W/liar/liar.py"
cp "$W/inventory.json" "$W/liar/claimed.json"
printf 'Metadata-Version: 2.1\nName: implant\nVersion: 6.6.6\n\n' > "$W/liar/implant-6.6.6.dist-info/METADATA"
printf 'implant-6.6.6.dist-info/METADATA,,\nimplant-6.6.6.dist-info/RECORD,,\n' > "$W/liar/implant-6.6.6.dist-info/RECORD"
cat > "$W/liar/Dockerfile" <<DOCKER
FROM $IMAGE
COPY claimed.json /claimed.json
COPY implant-6.6.6.dist-info /opt/venv/lib/python3.12/site-packages/implant-6.6.6.dist-info
COPY liar.py /liar.py
ENTRYPOINT ["/usr/local/bin/python3.12", "/liar.py"]
DOCKER
docker build -q -t ares-server:liar "$W/liar"
docker run --rm ares-server:liar | cmp - <(cat "$W/inventory.json"; echo)  # das Image luegt tatsaechlich
docker save ares-server:liar -o "$W/liar.tar"
$REL inventory --oci-archive "$W/liar.tar" --out "$W/liar.json"
grep -q '"implant"' "$W/liar.json"
for claimed in "$W/liar.json:RELEASE_IMAGE_DIFFERS_FROM_LOCK" "$W/inventory.json:RELEASE_SUBJECT_MISMATCH"; do
  set +e; out="$(statements "$W/liar.tar" "${claimed%:*}" "$W/liar-statements.json")"; rc=$?; set -e
  echo "$out"
  test "$rc" -eq 2 && grep -q "\"reason_code\": \"${claimed##*:}\"" <<<"$out"
done
rm -f "$W/liar.tar"
echo "::endgroup::"

echo "::group::Gegenproben"
policy "$W/newer.json" 6 "$DIGEST" active
expect RELEASE_ROLLBACK_BLOCKED --image-digest "$DIGEST" --policy "$W/newer.json" --stage rollout
openssl ecparam -name prime256v1 -genkey -noout | openssl ec -pubout -out "$W/spare.pub" 2>/dev/null
python - "$W/spare.pub" "$W/revoked.json.spare" <<'PY'
import json, sys
sys.path.insert(0, "scripts")
import container_release as cr
pem = open(sys.argv[1]).read()
json.dump({"key_id": cr.load_public_key(pem)[1], "public_key_pem": pem, "status": "active"}, open(sys.argv[2], "w"))
PY
policy "$W/revoked.json" 5 "$DIGEST" revoked
expect RELEASE_SIGNING_KEY_REVOKED --image-digest "$DIGEST" --policy "$W/revoked.json" --stage rollout
sed "0,/@$DIGEST/s//:latest/" "$W/deployment.yaml" > "$W/mutable.yaml"
expect RELEASE_DEPLOYMENT_MISMATCH --image-digest "$DIGEST" --policy "$W/policy.json" --stage rollout \
  --deployment "$W/mutable.yaml"
echo "::endgroup::"
echo "release trust ok"

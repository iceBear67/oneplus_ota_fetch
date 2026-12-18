#!/usr/bin/env python3
"""Query the ColorOS/OnePlus OTA service and download a ROM package."""

import argparse
import base64
import hashlib
import json
import os
import subprocess
import time

import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

DEFAULT_BASE_URL = "https://component-ota-cn.allawntech.com"
OTA_APP_VERSION = 17000004
SHARD_SIZE = 1024 * 1024 * 1024


def adb_getprop(name, default=""):
    try:
        out = subprocess.check_output(["adb", "shell", "getprop", name], stderr=subprocess.DEVNULL, timeout=5)
        return out.decode().strip() or default
    except Exception:
        return default


def getprop(name, default="", use_adb=True):
    if use_adb:
        value = adb_getprop(name, "")
        if value:
            return value
    return default


def device_profile(args):
    use_adb = not args.no_adb
    profile = {
        "ro.build.version.ota": getprop("ro.build.version.ota", "PLR110_11.C.13_1130_202611201022", use_adb),
        "ro.build.display.id": getprop("ro.build.display.id", "PLR110_17.0.1.201(CN01)", use_adb),
        "ro.build.version.release": getprop("ro.build.version.release", "17", use_adb),
        "ro.build.version.oplusrom.confidential": getprop("ro.build.version.oplusrom.confidential", "", use_adb),
        "ro.product.name": getprop("ro.product.name", "PLR110", use_adb),
        "ro.build.oplus_nv_id": getprop("ro.build.oplus_nv_id", "10010111", use_adb),
        "ro.oplus.pipeline_key": getprop("ro.oplus.pipeline_key", "", use_adb),
        "persist.sys.channel.info": getprop("persist.sys.channel.info", "", use_adb),
        "ro.oplus.pipeline.carrier": getprop("ro.oplus.pipeline.carrier", "", use_adb),
        "ro.oplus.company_id": getprop("ro.oplus.company_id", "", use_adb),
        "ro.separate.soft": getprop("ro.separate.soft", "24855", use_adb),
        "ro.product.brand": getprop("ro.product.brand", "OnePlus", use_adb),
        "ro.oplus.image.customize.name": getprop("ro.oplus.image.customize.name", "empty", use_adb),
        "ro.oplus.image.customize.type": getprop("ro.oplus.image.customize.type", "empty", use_adb),
        "ro.oplus.image.my_stock.type": getprop("ro.oplus.image.my_stock.type", "domestic_OnePlus", use_adb),
        "ro.vendor.oplus.market.name": getprop("ro.vendor.oplus.market.name", "一加 Ace 6T", use_adb),
        "ro.build.version.security_patch": getprop("ro.build.version.security_patch", "2026-11-01", use_adb),
        "ro.vendor.build.security_patch": getprop("ro.vendor.build.security_patch", "2026-11-01", use_adb),
        "ro.build.cota.version_code": getprop("ro.build.cota.version_code", "", use_adb),
        "ro.build.cota.version_name": getprop("ro.build.cota.version_name", "", use_adb),
        "ro.build.type": getprop("ro.build.type", "user", use_adb),
        "persist.sys.oplus.sota_ver_curr": getprop("persist.sys.oplus.sota_ver_curr", "new", use_adb),
        "persist.sys.sota_fwk.version": getprop("persist.sys.sota_fwk.version", "10", use_adb),
        "ro.boot.veritymode": getprop("ro.boot.veritymode", "enforcing", use_adb),
        "ro.boot.vbmeta.device_state": getprop("ro.boot.vbmeta.device_state", "locked", use_adb),
    }
    return profile


def short_ota_version(raw):
    parts = raw.split("_")
    if len(parts) >= 4:
        return "_".join(parts[:4])
    return raw


def coloros_version(confidential):
    text = confidential if confidential else "V1.0.0"
    lower = text.lower()
    suffix = "alpha" if lower.endswith("alpha") else ("beta" if lower.endswith("beta") else "")
    start = text.find("V") + 1
    end = text.find("_")
    if end == -1:
        end = len(text)
    return "ColorOS" + text[start:end].replace("\n", " ") + suffix


def is_rooted_by_boot_state(profile):
    verity = profile["ro.boot.veritymode"]
    device_state = profile["ro.boot.vbmeta.device_state"]
    if verity == "enforcing" or (verity == "eio" and device_state == "locked"):
        return False
    return True


def brand_name(profile):
    brand = profile["ro.product.brand"]
    if brand == "realme":
        return "realme"
    if brand == "OnePlus":
        return "oneplus"
    return "oppo"


def build_headers(profile, args, device_id):
    market = base64.b64encode(profile["ro.vendor.oplus.market.name"].encode()).decode()
    operator = profile["persist.sys.channel.info"] or profile["ro.oplus.pipeline.carrier"] or "default"
    headers = {
        "language": "zh-CN",
        "newLanguage": "zh-CN",
        "romVersion": profile["ro.build.display.id"].replace("\n", " "),
        "androidVersion": "Android " + profile["ro.build.version.release"],
        "colorOSVersion": coloros_version(profile["ro.build.version.oplusrom.confidential"]),
        "infVersion": "1",
        "otaVersion": args.ota_version or short_ota_version(profile["ro.build.version.ota"]),
        "model": profile["ro.product.name"],
        "mode": "manual",
        "nvCarrier": profile["ro.build.oplus_nv_id"],
        "pipelineKey": profile["ro.oplus.pipeline_key"],
        "operator": operator,
        "companyId": profile["ro.oplus.company_id"],
        "prjNum": profile["ro.separate.soft"],
        "brand": brand_name(profile),
        "brandSota": profile["ro.product.brand"],
        "osType": profile["ro.oplus.image.my_stock.type"],
        "marketName": market,
        "rsaVersion": "3",
        "version": "3",
        "deviceId": device_id,
        "x-otci-deviceId": hashlib.sha256(device_id.encode()).hexdigest().upper(),
        "Content-Type": "application/json; charset=utf-8",
    }
    return headers


def build_body(profile, device_id):
    rooted = "1" if is_rooted_by_boot_state(profile) else "0"
    c1 = rooted == "1"
    body = {
        "mode": 0,
        "time": int(time.time() * 1000),
        "isSuportPki": False,
        "isRooted": rooted,
        "isLocked": profile["ro.boot.vbmeta.device_state"] == "locked",
        "type": "1" if c1 else "0",
        "registrationId": "",
        "securityPatch": profile["ro.build.version.security_patch"],
        "securityPatchVendor": profile["ro.vendor.build.security_patch"],
        "strategyVersion": "",
        "customizeName": profile["ro.oplus.image.customize.name"],
        "customizeType": profile["ro.oplus.image.customize.type"],
        "supportDLTaste": "1",
        "cota": {
            "cotaVersion": profile["ro.build.cota.version_code"],
            "cotaVersionName": profile["ro.build.cota.version_name"],
            "buildType": profile["ro.build.type"],
        },
        "opex": {"check": False},
        "sota": {
            "sotaProtocolVersion": "2",
            "sotaProtocolVersionNew": ["apk", "rus", "apex"],
            "sotaVersion": profile["persist.sys.oplus.sota_ver_curr"],
            "otaUpdateTime": -1,
            "updateViaReboot": 2,
            "frameworkVer": profile["persist.sys.sota_fwk.version"],
            "supportLightH": "1",
        },
        "otaAppVersion": OTA_APP_VERSION,
        "deviceId": device_id,
        "duid": device_id,
        "h5LinkVersion": 7,
        "canUpgVer": "svt",
        "cacheVersion": {
            "id": "",
            "otaVersion": "",
            "checkOtaVersionTime": -1,
            "sotaVersion": "",
            "checkSotaVersionTime": -1,
            "tasteSotaVersion": "",
        },
    }
    return body


class OtaCrypto:
    def __init__(self, session, base_url):
        self.session = session
        self.base_url = base_url
        resp = session.post(base_url + "/crypto/cert/upgrade", json={"biz": "ota"}, timeout=30)
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("code") != 200:
            raise RuntimeError("cert upgrade failed: " + json.dumps(payload, ensure_ascii=False))
        data = payload["data"]
        cert = x509.load_pem_x509_certificate(data["cert4Encrypt"].encode())
        self.public_key = cert.public_key()
        self.cert_version = data["version"]
        self.key = os.urandom(32)
        self.iv = os.urandom(16)
        protected = self.public_key.encrypt(
            self.key,
            padding.OAEP(mgf=padding.MGF1(hashes.SHA1()), algorithm=hashes.SHA1(), label=None),
        )
        expire_ms = int((time.time() + 86400) * 1000)
        version = expire_ms * 10000 + int.from_bytes(os.urandom(2), "big") % 10000
        self.cipher_info = json.dumps(
            {
                "ota": {
                    "protectedKey": base64.b64encode(protected).decode(),
                    "version": version,
                    "certVersion": self.cert_version,
                }
            },
            separators=(",", ":"),
        )

    def encrypt_body(self, obj):
        raw = json.dumps(obj, separators=(",", ":")).encode()
        encryptor = Cipher(algorithms.AES(self.key), modes.CTR(self.iv)).encryptor()
        cipher = encryptor.update(raw) + encryptor.finalize()
        wrapped = json.dumps(
            {"cipher": base64.b64encode(cipher).decode(), "iv": base64.b64encode(self.iv).decode()},
            separators=(",", ":"),
        )
        return json.dumps({"params": wrapped}, separators=(",", ":"))

    def decrypt_body(self, body):
        wrapped = json.loads(body)
        cipher = base64.b64decode(wrapped["cipher"])
        iv = base64.b64decode(wrapped["iv"])
        decryptor = Cipher(algorithms.AES(self.key), modes.CTR(iv)).decryptor()
        return (decryptor.update(cipher) + decryptor.finalize()).decode()


def query_update(session, base_url, crypto, headers, body):
    payload = crypto.encrypt_body(body)
    resp = session.post(base_url + "/update/v6", headers=headers, data=payload, timeout=60)
    resp.raise_for_status()
    outer = resp.json()
    if outer.get("responseCode") != 200:
        return outer, None
    decrypted = crypto.decrypt_body(outer["body"])
    return outer, json.loads(decrypted)


def pick_component(response, name):
    components = response.get("components") or []
    if not components:
        return None
    if name:
        for item in components:
            if item.get("componentName") == name:
                return item
        raise SystemExit("component not found: " + name)
    for item in components:
        if item.get("componentName") == "my_manifest":
            return item
    return max(components, key=lambda c: int(c["componentPackets"]["size"]))


def download_url_for(component, url_type):
    packets = component["componentPackets"]
    if url_type == "manual":
        return packets.get("manualUrl") or packets.get("url")
    if url_type == "pcdn":
        return packets.get("pcdnAutoUrl") or packets.get("url")
    return packets.get("url") or packets.get("manualUrl")


def download_headers(profile, user_id):
    return {
        "Range": "",
        "userId": "oplus-ota|%d" % OTA_APP_VERSION,
        "marketName": base64.b64encode(profile["ro.vendor.oplus.market.name"].encode()).decode(),
    }


def range_get(session, url, headers, start, end):
    h = dict(headers)
    h["Range"] = "bytes=%d-%d" % (start, end)
    resp = session.get(url, headers=h, stream=True, timeout=60, allow_redirects=True)
    if resp.status_code != 206:
        body = resp.raw.read(512, decode_content=True)
        resp.close()
        raise RuntimeError("expected 206, got %d: %r" % (resp.status_code, body))
    return resp


def probe_download(session, url, headers, size):
    end = min(size - 1, 1024 * 1024 - 1)
    resp = range_get(session, url, headers, 0, end)
    first = resp.raw.read(32, decode_content=True)
    content_range = resp.headers.get("Content-Range", "")
    resp.close()
    print("probe ok: Content-Range=%s first_bytes=%r" % (content_range, first))


def download_file(session, url, headers, size, md5_expected, dest):
    part = dest + ".part"
    offset = os.path.getsize(part) if os.path.exists(part) else 0
    if offset > size:
        os.remove(part)
        offset = 0
    if dest and os.path.exists(dest) and os.path.getsize(dest) == size:
        print("file already exists: %s" % dest)
        return dest
    with open(part, "ab") as fh:
        while offset < size:
            end = min(offset + SHARD_SIZE - 1, size - 1)
            expected = end - offset + 1
            resp = range_get(session, url, headers, offset, end)
            got = 0
            for chunk in resp.iter_content(chunk_size=1024 * 1024):
                if not chunk:
                    continue
                fh.write(chunk)
                got += len(chunk)
            resp.close()
            if got != expected:
                raise RuntimeError("short read at %d: got %d expected %d" % (offset, got, expected))
            offset += got
            print("downloaded %d/%d bytes" % (offset, size))
    digest = hashlib.md5()
    with open(part, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    actual = digest.hexdigest()
    if md5_expected and actual.lower() != md5_expected.lower():
        raise RuntimeError("md5 mismatch: expected %s got %s" % (md5_expected, actual))
    os.replace(part, dest)
    print("saved %s (%s)" % (dest, actual))
    return dest


def main():
    parser = argparse.ArgumentParser(description="Fetch the latest ROM package from the ColorOS OTA server")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--ota-version", help="override the otaVersion request header")
    parser.add_argument("--device-id", default="0123456789abcdef" * 4)
    parser.add_argument("--no-adb", action="store_true", help="use built-in device properties")
    parser.add_argument("--url-type", choices=["manual", "auto", "pcdn"], default="manual")
    parser.add_argument("--component", help="component name to download")
    parser.add_argument("--list", action="store_true", help="list update components and exit")
    parser.add_argument("--probe", action="store_true", help="download the first 1 MiB only")
    parser.add_argument("--output", help="output file path")
    args = parser.parse_args()

    profile = device_profile(args)
    session = requests.Session()
    headers = build_headers(profile, args, args.device_id)
    crypto = OtaCrypto(session, args.base_url)
    headers["x-otci-cipherInfo"] = crypto.cipher_info
    body = build_body(profile, args.device_id)
    outer, response = query_update(session, args.base_url, crypto, headers, body)
    if response is None:
        print("query failed: responseCode=%s errMsg=%s" % (outer.get("responseCode"), outer.get("errMsg")))
        raise SystemExit(1)
    print("target version: %s (%s)" % (response.get("versionName"), response.get("otaVersion")))
    components = response.get("components") or []
    if args.list:
        for item in components:
            p = item["componentPackets"]
            print("%s %s size=%s type=%s md5=%s" % (
                item.get("componentName"), item.get("componentVersion"), p.get("size"), p.get("type"), p.get("md5")))
        return
    component = pick_component(response, args.component)
    if component is None:
        print("no components in response")
        raise SystemExit(1)
    packets = component["componentPackets"]
    size = int(packets["size"])
    md5_expected = packets.get("md5", "")
    url = download_url_for(component, args.url_type)
    print("component: %s %s size=%d type=%s" % (
        component.get("componentName"), component.get("componentVersion"), size, packets.get("type")))
    dheaders = download_headers(profile, args.device_id)
    if args.probe:
        probe_download(session, url, dheaders, size)
        return
    dest = args.output or "%s_%s.zip" % (component.get("componentName"), component.get("componentVersion"))
    download_file(session, url, dheaders, size, md5_expected, dest)


if __name__ == "__main__":
    main()

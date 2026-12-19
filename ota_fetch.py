#!/usr/bin/env python3
"""Query the ColorOS/OnePlus OTA service and download a ROM package."""

import argparse
import base64
import bz2
import hashlib
import io
import json
import lzma
import os
import shutil
import struct
import subprocess
import tempfile
import time
import zipfile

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
        "mode": getattr(args, "mode", "manual"),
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


class RemoteFile(io.RawIOBase):
    def __init__(self, session, url, headers, size, base=0, chunk_size=2 * 1024 * 1024):
        self.session = session
        self.url = url
        self.headers = headers
        self.size = size
        self.base = base
        self.chunk_size = chunk_size
        self.pos = 0
        self.buf = b""
        self.buf_pos = 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, offset, whence=io.SEEK_SET):
        if whence == io.SEEK_SET:
            new_pos = offset
        elif whence == io.SEEK_CUR:
            new_pos = self.pos + offset
        elif whence == io.SEEK_END:
            new_pos = self.size + offset
        else:
            raise ValueError("invalid whence")
        if new_pos < 0:
            raise ValueError("negative seek position")
        self.pos = new_pos
        return self.pos

    def read(self, n=-1):
        if n == 0 or self.pos >= self.size:
            return b""
        if n is None or n < 0:
            n = self.size - self.pos
        if not (self.buf_pos <= self.pos < self.buf_pos + len(self.buf)):
            fetch = min(self.size - self.pos, max(self.chunk_size, min(n, self.chunk_size * 8)))
            start = self.base + self.pos
            end = start + fetch - 1
            h = dict(self.headers)
            h["Range"] = "bytes=%d-%d" % (start, end)
            resp = self.session.get(self.url, headers=h, timeout=120)
            if resp.status_code != 206 and not (resp.status_code == 200 and start == 0):
                body = resp.raw.read(512, decode_content=True)
                resp.close()
                raise RuntimeError("expected 206, got %d: %r" % (resp.status_code, body))
            self.buf = resp.content
            self.buf_pos = self.pos
        offset = self.pos - self.buf_pos
        out = self.buf[offset:offset + n]
        self.pos += len(out)
        return out


class RemoteZip:
    def __init__(self, session, url, headers, size):
        self.session = session
        self.url = url
        self.headers = headers
        self.size = size
        self.file = RemoteFile(session, url, headers, size)
        self.zip = zipfile.ZipFile(self.file)

    def open_entry(self, name):
        info = self.zip.getinfo(name)
        header = RemoteFile(self.session, self.url, self.headers, 30, base=info.header_offset)
        raw = header.read(30)
        if len(raw) != 30 or raw[:4] != b"PK\x03\x04":
            raise RuntimeError("bad zip local header for " + name)
        fnlen, elen = struct.unpack_from("<HH", raw, 26)
        data_offset = info.header_offset + 30 + fnlen + elen
        return RemoteFile(self.session, self.url, self.headers, info.file_size, base=data_offset)


def parse_pb_fields(data):
    fields = []
    pos = 0
    while pos < len(data):
        key, pos = read_varint(data, pos)
        field = key >> 3
        wire = key & 7
        if wire == 0:
            value, pos = read_varint(data, pos)
        elif wire == 1:
            value = data[pos:pos + 8]
            pos += 8
        elif wire == 2:
            length, pos = read_varint(data, pos)
            value = data[pos:pos + length]
            pos += length
        elif wire == 5:
            value = data[pos:pos + 4]
            pos += 4
        else:
            raise RuntimeError("unsupported protobuf wire type %d" % wire)
        fields.append((field, wire, value))
    return fields


def read_varint(data, pos):
    value = 0
    shift = 0
    while True:
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7f) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7


def read_exact(stream, length):
    out = bytearray()
    while len(out) < length:
        chunk = stream.read(length - len(out))
        if not chunk:
            raise RuntimeError("unexpected end of payload")
        out.extend(chunk)
    return bytes(out)


def parse_payload_manifest(manifest):
    partitions = {}
    for field, wire, value in parse_pb_fields(manifest):
        if field != 13 or wire != 2:
            continue
        name = None
        size = None
        digest = None
        ops = []
        for pfield, pwire, pvalue in parse_pb_fields(value):
            if pfield == 1 and pwire == 2:
                name = pvalue.decode()
            elif pfield == 7 and pwire == 2:
                for nfield, nwire, nvalue in parse_pb_fields(pvalue):
                    if nfield == 1 and nwire == 0:
                        size = nvalue
                    elif nfield == 2 and nwire == 2:
                        digest = nvalue
            elif pfield == 8 and pwire == 2:
                op = {"type": 0, "data_offset": 0, "data_length": 0, "extents": [], "digest": None}
                for ofield, owire, ovalue in parse_pb_fields(pvalue):
                    if ofield == 1 and owire == 0:
                        op["type"] = ovalue
                    elif ofield == 2 and owire == 0:
                        op["data_offset"] = ovalue
                    elif ofield == 3 and owire == 0:
                        op["data_length"] = ovalue
                    elif ofield == 6 and owire == 2:
                        start_block = 0
                        num_blocks = 0
                        for efield, ewire, evalue in parse_pb_fields(ovalue):
                            if efield == 1 and ewire == 0:
                                start_block = evalue
                            elif efield == 2 and ewire == 0:
                                num_blocks = evalue
                        op["extents"].append((start_block, num_blocks))
                    elif ofield == 8 and owire == 2:
                        op["digest"] = ovalue
                ops.append(op)
        if name:
            partitions[name] = {"name": name, "size": size, "digest": digest, "ops": ops}
    return partitions


def extract_partition(remote_zip, part_name, dest):
    stream = remote_zip.open_entry("payload.bin")
    header = read_exact(stream, 24)
    if header[:4] != b"CrAU":
        raise RuntimeError("payload.bin does not start with CrAU")
    version, manifest_size, sig_size = struct.unpack_from(">QQI", header, 4)
    manifest = read_exact(stream, manifest_size)
    if sig_size:
        read_exact(stream, sig_size)
    data_base = 24 + manifest_size + sig_size
    partitions = parse_payload_manifest(manifest)
    if part_name not in partitions:
        raise RuntimeError("partition not found in payload: " + part_name)
    part = partitions[part_name]
    size = part["size"]
    print("partition %s size=%d ops=%d" % (part_name, size, len(part["ops"])))
    with open(dest, "wb") as fh:
        fh.truncate(size)
        for index, op in enumerate(part["ops"]):
            op_type = op["type"]
            if op_type in (6, 7):
                for start_block, num_blocks in op["extents"]:
                    fh.seek(start_block * 4096)
                    fh.write(b"\0" * (num_blocks * 4096))
                continue
            data_length = op["data_length"]
            if data_length == 0:
                continue
            stream.seek(data_base + op["data_offset"])
            compressed = read_exact(stream, data_length)
            if op["digest"]:
                actual = hashlib.sha256(compressed).digest()
                if actual != op["digest"]:
                    raise RuntimeError("operation digest mismatch at op %d" % index)
            if op_type == 0:
                raw = compressed
            elif op_type == 1:
                raw = bz2.decompress(compressed)
            elif op_type == 8:
                raw = lzma.decompress(compressed)
            else:
                raise RuntimeError("unsupported install operation type %d in %s" % (op_type, part_name))
            pos = 0
            for start_block, num_blocks in op["extents"]:
                block_len = num_blocks * 4096
                fh.seek(start_block * 4096)
                fh.write(raw[pos:pos + block_len])
                pos += block_len
            if index % 10 == 0:
                print("  op %d/%d type=%d raw=%d" % (index + 1, len(part["ops"]), op_type, len(raw)))
    if part["digest"]:
        digest = hashlib.sha256()
        with open(dest, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.digest() != part["digest"]:
            raise RuntimeError("partition digest mismatch for " + part_name)
    print("extracted %s -> %s" % (part_name, dest))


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
    parser.add_argument("--mode", choices=["manual", "taste", "auto", "push", "client_auto", "server_auto"], default="manual",
                        help="request mode header; taste returns the latest trial version")
    parser.add_argument("--extract-partition", help="stream a payload partition (e.g. boot) to a file")
    parser.add_argument("--extract-kernel", action="store_true", help="unpack boot.img and extract the kernel image")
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
    if args.extract_partition or args.extract_kernel:
        remote_zip = RemoteZip(session, url, dheaders, size)
        if args.extract_partition:
            dest = args.output or (args.extract_partition + ".img")
            extract_partition(remote_zip, args.extract_partition, dest)
            return
        out_dir = args.output or "kernel_out"
        os.makedirs(out_dir, exist_ok=True)
        boot_path = os.path.join(out_dir, "boot.img")
        extract_partition(remote_zip, "boot", boot_path)
        subprocess.run(["unpack_bootimg", "--boot_img", boot_path, "--out", out_dir], check=True)
        return
    dest = args.output or "%s_%s.zip" % (component.get("componentName"), component.get("componentVersion"))
    download_file(session, url, dheaders, size, md5_expected, dest)


if __name__ == "__main__":
    main()

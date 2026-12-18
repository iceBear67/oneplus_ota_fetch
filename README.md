# ota_fetch

从 ColorOS / OnePlus / OPPO 的 OTA 服务器查询系统更新并下载 ROM 包。

脚本复刻了 `com.oplus.ota` 的请求流程：向服务器获取 `ota` 业务证书，用 RSA 公钥封装 AES 密钥并生成 `x-otci-cipherInfo` 请求头，用 AES-CTR 加密 `/update/v6` 的请求体，解密响应后取出组件列表和下载地址。下载阶段按 1 GiB 分片使用 HTTP `Range` 拉取，完成后校验 MD5。

## 依赖

- Python 3
- `requests`
- `cryptography`

```bash
pip install requests cryptography
```

## 用法

```bash
# 查看帮助
python3 ota_fetch.py --help

# 列出服务器返回的更新组件
python3 ota_fetch.py --list --no-adb --ota-version PLR110_11.C.1_1000_202501010000

# 只探测下载地址和前 1 MiB 内容
python3 ota_fetch.py --probe --no-adb --ota-version PLR110_11.C.1_1000_202501010000

# 下载完整包
python3 ota_fetch.py --no-adb --ota-version PLR110_11.C.1_1000_202501010000 --output rom.zip
```

手机通过 adb 连接时，可以去掉 `--no-adb`，脚本会执行 `adb shell getprop` 读取机型的 OTA 版本、显示版本、NV ID、机型名称、市场名等属性。未连接设备时使用脚本内置的 OnePlus PLR110 默认值。

### 参数

| 参数 | 说明 |
| --- | --- |
| `--base-url` | OTA 服务地址，默认 `https://component-ota-cn.allawntech.com` |
| `--ota-version` | 覆盖请求头中的 `otaVersion` |
| `--device-id` | 请求使用的 64 位十六进制 deviceId |
| `--no-adb` | 不读取 adb，使用内置设备属性 |
| `--url-type` | 选择下载地址类型：`manual`、`auto`、`pcdn` |
| `--component` | 指定要下载的组件名，默认优先 `my_manifest` |
| `--list` | 列出组件信息后退出 |
| `--probe` | 只下载第一个 1 MiB 并打印 `Content-Range` |
| `--output` | 输出文件路径 |

## 查询版本说明

`/update/v6` 对每个 `otaVersion` 返回固定的升级目标。使用设备当前版本查询时，如果服务器没有该版本的下发记录，会返回：

```json
{"responseCode":2004,"errMsg":"... artifactV1Result is empty"}
```

此时可以指定更早的 `--ota-version` 查询。实测 `PLR110_11.C.1_1000_202501010000` 会返回 `PLR110_17.0.1.200(CN01)`，组件为 `my_manifest`，大小 `8817512098` 字节，MD5 `be313bb05f016ba67e93d0cc2e05bbb9`。

## 下载流程

1. `POST /crypto/cert/upgrade`，请求体 `{"biz":"ota"}`，拿到 `cert4Encrypt` 证书和 `version`。
2. 生成随机 32 字节 AES 密钥和 16 字节 IV，用证书公钥以 RSA-OAEP 加密密钥，作为 `protectedKey` 写入 `x-otci-cipherInfo`。
3. 用 AES-CTR 加密请求 JSON，按 `{"params":"{\"cipher\":\"...\",\"iv\":\"...\"}"}` 提交到 `/update/v6`。
4. 解密响应 `body`，读取 `components[].componentPackets` 里的 `url`、`manualUrl`、`pcdnAutoUrl`、`size`、`md5`。
5. 下载请求附带 `userId: oplus-ota|17000004` 和 Base64 编码的 `marketName`；`downloadCheck` 返回 302 跳转到 CDN 签名地址，再按 `Range: bytes=start-end` 分段下载。
6. 下载完成后校验整包 MD5。

## 注意

- 该脚本仅用于查询和下载公开接口返回的更新包，需要自行确认所在地区和服务条款。
- 下载得到的包为官方 OTA 包，安装前请确认签名和设备匹配。

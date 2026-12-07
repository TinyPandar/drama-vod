# Windows 注册表集成

**导航**: [Wiki 目录](index.md) | 上一页: [协议转换细节](6-2-协议转换细节.md) | 下一页: [多环境部署](6-4-多环境部署.md)

<details>
<summary>相关源码文件</summary>

- `.gitattributes`
- `docker-compose.yml`（`rabbitmq` 的 `user: "0:0"`、`minio` 的 `user: "0:0"`）
- `docker-compose.noiptables.yml`
- `nginx/entrypoint.d/05-vod-env.envsh`
- `README.md`（「遗留 bug 清理」第 4 条、「路线 A · 环境」）

</details>

> **适用范围说明**：本项目**不读写 Windows 注册表**，也不在任何操作系统层面持久化配置（配置只来自 `.env` 和 Compose 文件，见 [环境变量管理](2-3-环境变量管理.md)）。按模板的备选含义，本页记录与**平台相关**的兼容问题和仓库中已有的处理方式。

## Windows：换行符

**问题**：Windows 上 Git 默认 `core.autocrlf=true`，检出时把文本文件转成 CRLF。`nginx/entrypoint.d/05-vod-env.envsh` 由容器里的 `/bin/sh` 直接 source，带 `\r` 会执行失败，导致 Nginx 起不来（README「遗留 bug 清理」第 4 条）。

**处理**：仓库根目录的 `.gitattributes`：

```gitattributes
# 统一换行：仓库里一律存 LF。Windows（core.autocrlf=true）检出时其他文本文件照常可以是 CRLF，
# 但容器里直接执行的脚本必须是 LF，否则 /docker-entrypoint.d/ 下的 *.envsh 会因为 \r 执行失败。
* text=auto
*.envsh text eol=lf
*.sh    text eol=lf
```

README 记录的验证：用 `git -c core.autocrlf=true clone` 克隆后，只有 `05-vod-env.envsh` 检出为 LF，其余文本文件照常转成 CRLF；加入该文件时没有对已有文件做整体换行重写。

**如果你的检出早于这次改动**：删除该文件后重新检出，或执行 `git add --renormalize .` 后检查差异。

其他与 Windows 相关的注意点：

- 分支方案多次写明「不要改 Windows 或 `~/.claude/settings.json`」——即开发过程不修改开发者本机的系统设置。
- Python 脚本里的路径以 `/` 拼接对象键（`hls_verify.local_manifest` 统一用 `/`），与对象存储键一致。

## Docker Desktop：容器用户

| 服务 | 设置 | 原因（Compose 注释） |
|---|---|---|
| `rabbitmq` | `user: "0:0"` | Docker Desktop 上默认用户读不到 `erlang.cookie` |
| `minio` | `user: "0:0"` | 以 root 运行（Compose 文件没有注释原因） |

`RABBITMQ_ERLANG_COOKIE` 固定为 `drama-vod-dev-cookie`，只用于本地开发。

## 没有 iptables 的 Docker 守护进程

当 Docker 以 `--iptables=false` 运行时，内置 DNS（127.0.0.11）不工作，容器之间按服务名解析失败。叠加 `docker-compose.noiptables.yml`：

- 自定义网络 `172.28.0.0/24`，每个服务固定 IP；
- 通过 `extra_hosts` 把服务名写进每个容器的 `/etc/hosts`。

该文件没有列出 `vod-api`，而 Nginx 对 `vod-api` 用 `resolver 127.0.0.11` 动态解析，见 [自定义代理配置](6-1-自定义代理配置.md#没有-iptables-的-docker)。

## macOS（Apple Silicon）

README「路线 A」记录的环境：macOS + Apple M4，没有 Docker Desktop，用 colima（Lima，Apple Virtualization 虚拟机，4 核 / 6 GB）+ Docker CLI + Compose 插件，二进制放在仓库外的 `.phase3-tools/dockerkit/`，不装进系统；引擎是虚拟机里的 Linux Docker。

同一记录中的其他平台问题：

- 宿主访问 Maven Central 返回 403（本机代理），改在 `maven:3.9-eclipse-temurin-21` 容器里跑 `mvn test`。
- 本机 Node 24 缺动态库，控制台在 `node:24` 容器里构建。

## 镜像架构

- Worker 使用 `mwader/static-ffmpeg:7.1` 提供的静态编译 ffmpeg / ffprobe，直接拷进 `python:3.12-slim`，不依赖 apt。
- 其他服务使用官方或 Chainguard 镜像。仓库没有为特定 CPU 架构固定镜像摘要。

## 浏览器与客户端平台

| 平台 | 接入方式 |
|---|---|
| 支持 MSE 的浏览器 | hls.js（CDN 加载），Key 请求带 `Authorization` 头 |
| iPhone / Safari 原生 HLS | `native_master_url`，token 写进 URL |

README 说明：控制台与播放页还没有在 Safari、Firefox、真实手机上检查过；原生 HLS 改写只用 ffmpeg 不带请求头的方式验证过。

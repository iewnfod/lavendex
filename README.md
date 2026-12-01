# Lavendex

Lavendex 是 [SearXNG](https://github.com/searxng/searxng) 的定制 fork（自用实例
`search.iewnfod.com`），不向上游提交改动。上游项目的完整介绍见
[README.rst](./README.rst) 与 [searxng.org](https://docs.searxng.org/)。

Lavendex 与 SearXNG 项目没有隶属关系，名称仅用于区分本 fork；代码与上游一致
采用 AGPL-3.0-or-later。

## 这个 fork 做了什么

### 1. 界面深度定制

- 薰衣草色调、Google 风格主题（`searx/static/custom.css` + `custom.js`）
- 搜索结果展示站点名、相对时间、关键词高亮
- 右上角 SSO 账户区：圆形头像（SSO 头像或首字母）、下拉菜单（首选项 / 管理 / 退出登录）
- footer 精简：源代码 / 上游源代码 / 隐私政策 / 关于

### 2. 内核级搜索结果缓存

减少对上游搜索引擎（尤其是有免费配额的 API 引擎）的请求：重复搜索直接由
服务端缓存回答，**完全不联系引擎**。

- 缓存按查询内容组织（查询词、语言、引擎集合、页码等），**不关联用户身份**；
  登录（含 API 引擎）与匿名用户的结果互相隔离
- 支持 HTML / JSON / CSV / RSS 全格式，POST 搜索同样生效
- 后端自动选择：Valkey（多 worker 共享）→ SQLite 回退
- 默认 TTL 30 分钟，空结果 60 秒防穿透；响应头 `X-SXNG-Cache: HIT|MISS|BYPASS`
- 替代了旧方案的外挂 nginx 页面缓存（已移除）

### 3. OIDC 用户系统

- 通过任意 OpenID Connect SSO 登录（PKCE，自动发现端点），**无密码系统**
- SSO 的 `sub` 作为用户唯一键，仅保存身份字段、登录时间与偏好
- **引擎令牌权限**：管理员在 `/custom/admin` 按用户开关；有权限的登录用户
  可直接使用 token 保护引擎（braveapi / serper），令牌本身始终留在服务器
  `settings.yml`，不再分发给浏览器
- **偏好云同步**：登录用户保存偏好时同步到账户，新设备登录自动恢复
- 隐私声明作为普通 info 页提供（`/info/<locale>/privacypolicy`）

## 兼容性设计（升级不痛苦）

所有 fork 代码集中在 `searx/custom/` 新包；对上游现有文件只有
`searx/webapp.py` 的 6 行扩展点（带标记注释）；模板用 Jinja `ChoiceLoader`
覆盖、静态文件与引擎全部使用上游不存在的新文件名；运行时行为通过
monkey-patch 挂接。上游合并流程与检查清单见 [FORK.md](./FORK.md)。

```bash
git fetch upstream && git merge upstream/master   # 冲突面≈0
.venv/bin/python -m nose2 -s tests/unit           # 409 tests
```

## 部署

构建本仓库镜像（`container/Dockerfile`），实例配置（含 API key / 引擎 token
等 secrets）留在服务器 `/etc/searxng/`，不进本仓库。部署时把实例名设为
`Lavendex`（它决定浏览器标题和 OpenSearch 名称）：

```yaml
general:
  instance_name: "Lavendex"
```

完整步骤见 [FORK.md](./FORK.md) 的 Deployment 小节。

## 许可证与合规

- 本项目与上游一致，采用 **AGPL-3.0-or-later**
- **logo 素材不在 AGPL 范围内**：薰衣草插画来自 Vecteezy（Free License，
  需署名），单独按其原许可授权，见 [NOTICE.md](./NOTICE.md)
- 部署即触发 AGPL §13 的源码提供义务：**先 push、再部署**；footer 的
  "源代码"链接保持指向本仓库
- 本实例的数据实践（登录记录、缓存、偏好）详见隐私政策页

# 部署步骤（DEPLOY）

本项目已在本地完整建好，**下面这几步必须由人操作**（助手没有权限做）：

## 1. 创建公开仓库 `caishen-zhilu`

- 在 GitHub（账号 `yg0082`）新建公开仓库，名字 `caishen-zhilu`。
- **不要勾选** "Add a README file"（本项目自带 README，勾了会冲突）。
- 不需要选 .gitignore、license（项目自带 .gitignore）。

## 2. 推送本项目

在有 git 的机器上（或 GitHub 网页上传）：

```bash
cd ~/workspace/a-share-model/github-app
git init
git add .
git commit -m "财神指路 APP v1：网页版 + 模型交付（2026-12-04）"
git branch -M main
git remote add origin https://github.com/yg0082/caishen-zhilu.git
git push -u origin main
```

注意：`models/live/` 里现在只有 `manifest.json`（占位，status 为 pending），
三件套还没进仓库——等 ssbox 第一次交付成功后会自动推上来（见第 3 步）。
`data/` 里已有 2026-12-04 的数据文件，可以直接推。

推送前自查：`git status` 里不应出现 `.github_token`、`train_state.json`、
`*.log`、`__pycache__/`（.gitignore 已挡住，万一出现先删掉再推）。

## 3. 创建 PAT（模型交付用）并放到 ssbox

模型交付（ssbox → `models/live/`）需要一个细粒度 PAT：

1. GitHub → Settings → Developer settings → Personal access tokens →
   Fine-grained tokens → Generate new token。
2. 只给 **这一个仓库** `yg0082/caishen-zhilu` 的权限：
   Repository permissions → **Contents：Read and write**。
   其他权限一律不给。
3. 有效期建议 1 年，到期前换新（换新后重新放到 ssbox 即可）。
4. 把 token 放到 ssbox 的 `/home/container/.github_token`（面板 Files 上传，
   权限 0600，文件里只写 token 本身，不要加换行以外的东西）。
5. **token 只走面板文件，绝不在聊天、邮件、群里发。**

放好后，ssbox 调度器下一次交付时会自动用它推三件套；
没放之前交付会失败（`DELIVERY FAILED (no GitHub, no catbox)`），
模型留在服务器上，调度器每小时重试一次，不会丢。

验证：推成功后仓库 `models/live/` 里出现三件套 + 新的 `manifest.json`
（status 为 delivered，trained_at 为最新训练时间）。

## 4. 开通 GitHub Pages（网页版 APP 上线）

1. 仓库 → Settings → Pages → Build and deployment → Source 选
   **Deploy from a branch**，Branch 选 `main`、文件夹选 `/ (root)`。
2. 保存后等 1 分钟，访问 `https://yg0082.github.io/caishen-zhilu/`。
3. 以后每天 `data/` 更新并推送后，页面自动显示最新数据
   （`index.html` 里的更新器会把准确率、持仓卡片等静态部分也刷新）。

## 5. 以后：发 Android 版 APP（暂不做）

等模型跑顺之后再做，路线（二选一，到时再定）：

- **A. 套壳**：把 `index.html` + `data/` 打进一个 Android WebView 壳
  （参考批量测IP的做法：GitHub Actions 编 APK），手机上装 APK 即用。
- **B. 纯网页**：只用 GitHub Pages，手机浏览器打开、加到主屏幕，
  不用装 APK。

现在不用选，网页版先跑起来再说。

---

## 本次明确没做的事（及原因）

- **没创建仓库**：GitHub 连接器的建仓库接口返回 403，没权限；只能人来建。
- **没创建 PAT**：PAT 只能由账号本人在 GitHub 网页上创建，助手不能代劳。
- **没推送**：仓库还不存在，无处可推。
- **没开通 Pages、没发 APK**：等仓库建好、模型跑顺之后再做（用户 2026-12-04 定：
  先在 GitHub 上做完整版，真正发布等模型跑顺）。
- **没动线上空间、每日管线、ssbox 文件**：本项目只新增 `github-app/`，
  不改任何已在跑的东西。
- **仓库里没有任何密钥**：token、UUID、API key、Drive 真实 ID 都不在项目里；
  `code/ssbox_config.example.json` 是模板，真实值只在 ssbox 的
  `/home/container/ssbox_config.json` 里。

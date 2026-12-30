# 热点快讯 · Even G2 自定义新闻看板小组件 & 交互阅读器

专为 **Even Realities G2** 智能眼镜打造的 **0 费用、零后端** 中文热点新闻应用，包含：

1. **Dashboard Widget（眼镜看板小组件）**
   - **卡片视图（352×288）**：仅展示标题，一眼扫完 科技（36氪）+ 金融（财联社加红/东财要闻）+ 体育（虎扑热门/懂球帝头条）。
   - **展开视图（576×288）**：展开后直接阅读这 3 条精选头条的**标题 + 新闻摘要**。
2. **Plugin（眼镜端交互阅读器 + 手机伴侣页）**
   - 眼镜端支持上下滑动浏览近 20 条热门新闻、轻点阅读完整分页摘要、双击返回、以及通过菜单/首行切换 **全部 / 科技 / 金融 / 体育** 频道。
3. **全自动免费托管（GitHub Actions + GitHub Pages）**
   - 每 15 分钟自动抓取高信噪比热点（财联社只抓加红 A/B 级重要电报、36氪优先重点快讯与热榜、虎扑/懂球帝只抓头条和高亮热帖），生成 `news.json` 发布到 GitHub Pages。

## 快速上线步骤

### 1. 推送到公开 GitHub 仓库并开启 Pages
1. 在 GitHub 新建公开仓库 `even-g2-news`，推送本目录代码到 `main` 分支。
2. 打开仓库 **Settings → Pages → Build and deployment → Source**，选择 **GitHub Actions**。
3. 进入仓库 **Actions** 页面，手动运行一次 `Update Even G2 News Feed`，稍等约 30 秒即可通过 `https://<你的GitHub用户名>.github.io/even-g2-news/news.json` 访问实时新闻 JSON。
4. 运行 `Build Even G2 Package (.ehpk)`，在 Artifacts 中可直接下载编译打包好的 `custom-news.ehpk` 和 `icon.png`。

### 2. 本地测试 & 个人自用安装（Beta 通道，无需公开上架）

如果本地安装了 Node.js (v20+)：

```bash
# 1. 一键写入你的 GitHub Pages 地址
python3 scripts/configure_repo.py <你的GitHub用户名> even-g2-news

# 2. 生成图标、抓取最新测试数据并静态校验
python3 scripts/generate_icon.py
python3 scripts/fetch_news.py
python3 scripts/validate_widget.py

# 3. 安装依赖 & 本地启动预览
npm install
npm run dev
# 另开终端生成二维码，用手机 Even App -> Developer hub -> Widget preview 扫码预览：
npx evenhub qr --url http://<你的电脑局域网IP>:5173/

# 4. 打包并通过个人 Beta 通道永久安装到自己眼镜（无需商店审核）
npm run build
npm run pack
npx evenhub login
npx evenhub create custom-news.ehpk --name "热点快讯" --tagline "科技金融体育头条与摘要" --icon icon.png
npx evenhub testers add <你的Even账号邮箱>
npx evenhub promote 1.0.0 --to beta
```

最后去邮箱点击接受测试邀请，打开手机 **Even Realities App → Me → Beta tester** 安装，并在应用设置中开启 **Glasses widget** 即可添加到看板。

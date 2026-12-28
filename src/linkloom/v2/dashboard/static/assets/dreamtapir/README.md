# DreamTapir 视觉素材挂载点

素材放在上一级 `static/assets/` 下，由本目录的 `assets.css` 通过 CSS 变量引用。
素材文件缺失时，变量可以改回 `none`，界面使用代码绘制的占位。

| 文件（相对 `static/assets/`） | 用途 | CSS 变量 |
| --- | --- | --- |
| `tapir-mascot-transparent.png` | 顶栏小头像、首页顶部和空状态里的食梦貘（透明背景） | `--dt-mascot-image` |
| `tapir-mascot.png` | 深蓝底的食梦貘主图，备用，当前没有页面引用 | 无 |
| `empty-state.png` | 第一次打开时的「星图待点亮」插画，中央留白叠加文字和两个入口按钮 | `--dt-empty-image` |
| `dreaming-motion/frame-1-gather.png`、`frame-2-weave.png` | 导入时的「整理中」动画，两帧用 CSS 透明度交叉淡入淡出，约 3.2 秒一轮；系统设置了「减少动态效果」时只显示第 2 帧 | `--dt-frame-1`、`--dt-frame-2`、`--dt-organizing-image` |

约定：

- 不要在图片里画文字，文字和星图节点都由代码绘制。
- 页面的内容安全策略只允许 `self` 与 `data:` 图片，所以素材必须放在 `static/assets/` 下，不能引用外部地址。
- 服务器只提供 `static/` 目录内的文件，`..`、反斜杠和目录请求一律返回 404。

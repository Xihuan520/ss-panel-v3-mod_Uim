# 附件抓取与补救审计

## 总览

- 首轮识别候选 URL：1133
- 首轮新下载：1133；成功：1108；失败：25
- 标准 Markdown/Release 图片清单记录：1；失败：0
- 第二轮补救：25 项，成功 9 项，仍不可得 16 项。

## 已补救

9 个 `api.github.com/repos/.../contents/...?ref=<commit>` 链接属于 PR/Commit JSON 中的源码 API 地址，不是独立二进制附件。已按对应提交从本地完整 Git 历史导出到：

```text
mirror/attachments/rescue/git-contents/<commit>/<path>
```

完整 Git Bundle 也保留了这些提交、分支、PR 引用和文件内容。

## 仍无法从源站取得的外链

以下地址主要来自旧版第三方前端组件中的示例图片、文档链接或外部服务资源；源站返回 404/403/503、域名无法解析，且 Internet Archive 未找到可用快照。它们不是上游 Release 资产，也不是 PR 评论中的用户上传附件。

| URL | 来源文件 | 最后错误 |
|---|---|---|
| `https://raw.githubusercontent.com/GeekQu/PANEL_DOC/master/GeekQu` | config/.config.example.php | ('Connection aborted.', RemoteDisconnected('Remote end closed connection without response')) |
| `http://bufanyun.cn-bj.ufileos.com/uploads_ml/20200225_ee8edecdb148d579db6cb0e9904e6362.png` | app/Controllers/Admin/AgentController.php<br>app/Models/AgentConfig.php | no snapshot |
| `https://raw.githubusercontent.com/lhie1/Rules/master/SSEncrypt.module` | app/Utils/AppURI.php | no snapshot |
| `https://d2v9y0dukr6mq2.cloudfront.net/video/thumbnail/J9H9WF0/night-sky-full-of-stars-fantasy-animation-made-of-magical-sparkly-light-particles-flickering-on-a-purple-blue-gradient-background_bajacpz7x_thumbnail-full01.png` | public/assets/css/blk-design-system.css<br>public/assets/public/css/blk-design-system.css | no snapshot |
| `http://source.icu-project.org/repos/icu/data/trunk/charset/data/xml/gb-18030-2000.xml` | public/theme/malio/assets/modules/datatables/datatables.js | no snapshot |
| `https://www.ecma-international.org/news/TC45_current_work/Office%20Open%20XML%20Part%204%20-%20Markup%20Language%20Reference.pdf` | public/theme/malio/assets/modules/datatables/datatables.js | no snapshot |
| `http://ktug.org/~nomos/harfbuzz-hangul/hangulshaper.pdf` | public/theme/malio/assets/modules/datatables/datatables.js | no snapshot |
| `http://www.example.com/image.png` | public/theme/malio/assets/modules/codemirror/mode/textile/test.js<br>public/theme/material/editor/lib/codemirror/mode/textile/test.js | no snapshot |
| `http://www.civil.usherbrooke.ca/cours/gci215a/empire-state-building.jpg` | public/theme/malio/assets/modules/codemirror/mode/javascript/json-ld.html<br>public/theme/material/editor/lib/codemirror/mode/javascript/json-ld.html | no snapshot |
| `http://infocenter.arm.com/help/topic/com.arm.doc.qrc0001l/QRC0001_UAL.pdf` | public/theme/malio/assets/modules/codemirror/mode/gas/gas.js<br>public/theme/material/editor/lib/codemirror/mode/gas/gas.js | no snapshot |
| `http://infocenter.arm.com/help/topic/com.arm.doc.ddi0301h/DDI0301H_arm1176jzfs_r0p7_trm.pdf` | public/theme/malio/assets/modules/codemirror/mode/gas/gas.js<br>public/theme/material/editor/lib/codemirror/mode/gas/gas.js | no snapshot |
| `https://s.yimg.com/os/mit/media/m/weather/images/icons/l/44d-100567.png` | public/theme/malio/assets/modules/simple-weather/jquery.simpleWeather.js<br>public/theme/malio/assets/modules/simple-weather/jquery.simpleWeather.min.js | no snapshot |
| `https://upload.wikimedia.org/wikipedia/commons/2/29/Serbia_location_map_%28with_Kosovo%29.svg` | public/theme/malio/assets/modules/jqvmap/dist/maps/jquery.vmap.serbia.js | no snapshot |
| `http://www.google.com/images/logo_sm.gif` | public/theme/malio/assets/modules/codemirror/mode/css/gss.html | no snapshot |
| `https://upload.wikimedia.org/wikipedia/commons/2/2e/BlankMapTurkishProvincesRegions.svg` | public/theme/malio/assets/modules/jqvmap/dist/maps/jquery.vmap.turkey.js | no snapshot |
| `http://ethanschoonover.com/solarized/img/solarized-palette.png` | public/theme/malio/assets/modules/codemirror/theme/solarized.css<br>public/theme/material/editor/lib/codemirror/theme/solarized.css | no snapshot |

## 清单与原始证据

- 首轮下载清单：`extra-manifest.jsonl`
- 首轮汇总：`extra-summary.json`
- 标准图片清单：`manifest.jsonl`
- 补救明细：`rescue/rescue-manifest.jsonl`
- 补救汇总：`rescue/rescue-summary.json`
- 失败响应/网络错误：`errors/` 与 `rescue/` 下对应文件。

上游仓库没有 Release、Tag 或 Release 附件；本次生成的源码快照、Git Bundle、元数据归档和校验文件均上传到本仓库的 `mirror-nightly-*` 预发布 Release。

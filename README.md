# MIMIBlender

- 配套 Blender 版本：**Blender 5.2 及以上**
- 最新版下载：https://github.com/StarBobis/MIMIBlender/releases/latest
- 在蓝图编辑器中选中节点后按 `Ctrl+C`，切到目标蓝图窗口按 `Ctrl+V`。也可用右键菜单中的「复制蓝图节点」「粘贴蓝图节点」。框内节点、分组、选中节点之间的连线和节点设置一并保留。跨项目时，节点引用的外部文件仍需可访问。
- 手工替换贴图时，保留生成目录 `Textures` 中原有的文件名。重新生成 Mod 时，默认贴图只会补齐缺失文件。蓝图中显式指定的贴图按节点设置更新。

---

- Requires **Blender 5.2+**
- Latest release: https://github.com/StarBobis/MIMIBlender/releases/latest
- Select nodes in the blueprint editor and press `Ctrl+C`, then press `Ctrl+V` in the destination blueprint. The context menu also offers **Copy Blueprint Nodes** and **Paste Blueprint Nodes**. Frames, groups, links within the selection and node settings are preserved. External files referenced by nodes must remain accessible.
- To replace a texture manually, keep its existing filename in the generated `Textures` folder. Regenerating the Mod fills in missing default textures. Explicit blueprint texture assignments update their output as configured.

# 本地语义动作库

语义动作库只选择已录制、已准备并人工审核的本人动作。当前没有新动作登记时，`available: []`，界面与服务应报告 `fallback: "stable-pose"`。MuseTalk 可以按实时语音改变口型，但不能凭语义生成新的身体动作。现有视频反复循环不等于新动作生成，动作库不随机选择、不反向播放、不循环复用标注片段。

固定注册位置是运行时根目录下的 `motion-library/manifest.json`。`asset_id: "profile"` 只表示现有 `LiveTalking/data/avatars/teacher_video_v1` 准备缓存；其他 ID 只表示 `motion-library/assets/<asset_id>`。注册清单和网页请求不能携带文件路径或 URL。原始视频、照片、参考音频、密钥及已有准备缓存均不修改，导入不读取原视频或参考音频。

## 先补录真实动作

1. 使用与当前头像相同的本人、机位、裁剪构图、光线、衣着和背景。全程把脸、双手与上身保留在画面中，保持可见边缘；不要让手遮住嘴部。
2. 每条录像先保持中性姿态约 1 秒，再完成一次自然动作，最后回到同一中性姿态并保持约 1 秒。片段首尾应有匹配的肩膀、头部、手部位置。相邻动作切换是否自然必须人工观看确认；本系统不生成过渡身体帧。
3. 分别录制 `neutral`（中性停留）、`explain`（讲解）、`question`（提问）、`enumerate`（列举）、`emphasize`（强调）、`point_left`（指向屏幕左侧）、`compare`（比较）、`summary`（总结）、`listen`（倾听）。没有素材的动作保持不可用。动作语义由人工审核决定，不能把同一条无关视频的完整区间重复注册为多种动作。
4. 使用已有准备流程，在独立运行时/暂存根目录中准备新缓存，并完成人物 alpha、jaw mask、VAE latent 与人工画面 QA。准备脚本目前有固定头像 ID、构图裁剪和输出参数，应先确认新拍摄符合这些参数。禁止直接对当前已完成缓存再次运行准备流程。新缓存必须有 `ready.json`，`status: "ready"`、`completion_validated: true`、`local_only: true`，25 fps、2–300 帧，且与当前头像的尺寸一致。
5. 观看准备缓存的首尾帧与中间动作，找出包含完整动作且首尾为中性姿态的区间。索引采用准备缓存的 25 fps 帧号，首尾均包含。不要直接使用原始视频的帧号；准备流程可能采样、裁剪或限制帧数。

## 建立空库与人工注册

以下示例中的运行时路径和暂存路径必须换成自己的本地绝对路径。使用已安装 PyTorch、Pillow、OpenCV 的隔离运行时 Python；本流程不安装模型，也不下载任何资源。

```powershell
python local_avatar_runtime/import_motion_library.py --root "D:\数字人" init
```

这只创建空清单，不分析现有私人素材，也不默认登记动作。若已人工审核现有准备缓存中确实包含某动作，可以仅标注该区间，原缓存不变：

```powershell
# 这里只是参数格式示例，75、120不代表当前素材已被审核为讲解动作。
python local_avatar_runtime/import_motion_library.py --root "D:\数字人" register-cache --asset-id profile --cue explain --start 75 --end 120 --reviewed-neutral-endpoints
```

若动作来自独立完成的新准备缓存，导入只复制 RGB、人物 alpha、jaw mask、坐标和 latent，并去掉准备元数据中的私人来源字段：

```powershell
python local_avatar_runtime/import_motion_library.py --root "D:\数字人" import-cache --source-prepared-cache "D:\动作暂存\LiveTalking\data\avatars\teacher_video_v1" --asset-id explain_take1 --cue explain --start 0 --end 100 --reviewed-neutral-endpoints
```

同一独立缓存中还包含另一个经过审核的完整动作时，可用其固定 ID 追加区间：

```powershell
python local_avatar_runtime/import_motion_library.py --root "D:\数字人" register-cache --asset-id explain_take1 --cue summary --start 130 --end 200 --reviewed-neutral-endpoints
```

`--reviewed-neutral-endpoints` 表示操作者已经人工确认首尾中性姿态，不能替代观看与审核。导入拒绝未完成缓存、路径/URL 类型的 asset ID、网络目录、符号链接/Windows junction、缺帧、多余帧、哈希不符、不安全 pickle、latent 形状不符或资源超限。现有资产 ID 与语义 cue 不会自动覆盖。清单绑定 `ready.json` 的 SHA-256；后续更改已登记缓存使该登记失效，需要重新审核。

注册清单示意（SHA-256 应由 CLI 生成，勿复制示例值）：

```json
{
  "version": 1,
  "profile_id": "teacher_video_v1",
  "actions": [
    {
      "cue": "explain",
      "asset_id": "explain_take1",
      "frame_start": 0,
      "frame_end": 100,
      "neutral_start": 0,
      "neutral_end": 100,
      "reviewed": true,
      "ready_sha256": "由导入程序填入完整64位小写SHA-256"
    }
  ]
}
```

## 运行时渲染契约

`load_motion_manifest(root, profile)` 接受选中的 allowlist profile ID 或 `select_profile` 的公开 descriptor，返回可 JSON 序列化的 `MotionLibrary`。`library.public_descriptor()` 包含 `available`、`fallback: "stable-pose"` 与审核动作信息，没有私人文件路径。运行时根目录只保存在对象的服务端属性中。缺失清单等价空库；无效清单抛 `ValueError`，服务启动应捕获错误并回退 `empty_motion_descriptor(profile)` 和固定中性帧，不能继续播放未审核动作。

`plan_motion(cue, library, neutral_frame=75)` 返回 `{cue, mode, asset_id, frame_start, frame_end, hold_frame, recorded}`。`neutral_frame` 应由本地已准备 profile 提供，例如服务选定的中性 `loop_start`，不能来自浏览器任意参数。可用动作采用 `recorded_once_then_hold`，仅按原记录方向播放一次，之后停在审核结尾；缺失动作采用 `stable_body`，所有身体帧索引固定为中性帧。`motion_frame_index(plan, source_index)` 是无随机数、无取模的统一索引。

`load_motion_cache(library, asset_id)` 只接受已注册 ID，按固定目录读取并校验缓存，返回六元组：

```python
(rgb_frames, bgr_jaw_masks, face_coords, mask_coords, cpu_latents, grayscale_alpha_frames)
```

前五项的顺序与 MuseTalk 头像缓存一致。坐标仅允许 primitive pickle，禁止 globals 与持久引用；latent 使用 `torch.load(..., map_location="cpu", weights_only=True)`，并在加载前检查 ZIP 存储上界。该 helper 不依赖上游不安全的缓存反序列化，不加载模型、不把资产搬到 GPU。

每个音频时间点的身体索引 `i = motion_frame_index(plan, source_index)` 必须同时用于 `rgb_frames[i]`、`cpu_latents[i]`、`face_coords[i]`、`mask_coords[i]`、`bgr_jaw_masks[i]`、`alpha_frames[i]`。UNet/VAE 输出只按该帧对应的坐标与 jaw mask 合成口型，身体 RGB 保留真实记录；输出使用同帧 alpha。口型与语音按现有时钟同步，身体动作缺失不阻止语音口型推理。动作切换时将 `source_index` 从 0 开始，中止/取消不得继续推进被取消动作。

8 GB GPU / 16 GB 内存机器只保留主 profile 与至多一个外部动作 CPU 缓存；切换外部资产时释放前一个。仅将当前推理 batch 的 latent 送入 GPU，避免整个动作库常驻 GPU。每缓存最多 300 帧、600 MiB 解码内存/磁盘，库总磁盘最多 2 GiB、最多九种 cue。alpha 稳定处理可在选中缓存加载后按现有 CPU 算法执行，不改原始文件。公开 profile 的原帧数与运输尺寸不能因为外部动作缓存而改变。

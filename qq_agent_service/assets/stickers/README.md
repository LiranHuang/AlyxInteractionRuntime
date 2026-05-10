# QQAgent Sticker Library

QQMA can send a sticker only by outputting a whitelisted internal token:

```text
[[sticker:cat_smile]]
```

QQAgent resolves that ID through `manifest.json` and sends the local image as a NapCat image segment. Model output can never reference arbitrary paths, URLs, or base64.

## Import an external sticker

1. Copy the image into this directory:

```bash
cp /path/to/image.webp /home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service/assets/stickers/cat_smile.webp
```

2. Add an entry to `manifest.json` under `stickers`:

```json
{
  "cat_smile": {
    "file": "cat_smile.webp",
    "description": "开心、卖萌、友好、轻松夸奖",
    "tags": ["happy", "cute", "praise", "friendly"]
  }
}
```

3. Restart QQAgent:

```bash
systemctl --user restart qqagent.service qqagent-worker.service
```

## Manifest rules

- Sticker ID: lowercase recommended, only letters/numbers/underscore/hyphen, max 64 chars.
- File path: relative filename under this folder only.
- Allowed formats: `.png`, `.jpg`, `.jpeg`, `.webp`, `.gif`.
- Do not use absolute paths, `..`, URLs, or base64 in manifest.
- `description` and `tags` are shown to QQMA so it can choose the right sticker by meaning.

## Example full manifest

```json
{
  "version": 1,
  "format": "QQAgent sticker manifest",
  "stickers": {
    "ok": {
      "file": "ok.png",
      "description": "确认、收到、赞同、任务完成",
      "tags": ["ok", "done", "agree"]
    },
    "shock": {
      "file": "shock.webp",
      "description": "震惊、疑惑、离谱、吐槽",
      "tags": ["surprised", "confused", "funny"]
    }
  }
}
```

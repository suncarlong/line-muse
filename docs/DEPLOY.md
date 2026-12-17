# 部署手冊：Cloudflare 轉接層（Worker + D1）

架構回顧：LINE webhook → Worker（驗簽）→ D1 佇列 → 後端心跳往外拉
（`RELAY_BASE_URL` + `RELAY_POLL_TOKEN`）→ 路由／資料管線／專家 →
核准後後端直接呼叫 LINE API 回群組。設計細節見
[ARCHITECTURE.md](ARCHITECTURE.md) 與 [LINE-接入方案.md](LINE-接入方案.md)。

所有憑證走環境變數或 secret 管理（範例見 [`../.env.example`](../.env.example)），
不要把真實 token、群組 ID、使用者 ID 寫進 repo 或貼在聊天裡。

## 前置

- Cloudflare 帳號（免費方案即可，Workers + D1）。
- LINE 官方帳號並啟用 Messaging API；取得 Channel Secret 與
  Channel Access Token。
- 後端主機（VM 或任何能主動向外連線的機器，不需要公開入口）。

## 步驟 1：建 D1 並套用 schema

```bash
cd relay-worker
# wrangler.toml 的 database_id 先留 placeholder，建好後填回
wrangler d1 create line-investment-assistant-relay
wrangler d1 execute line-investment-assistant-relay --remote --file schema.sql
```

把回傳的 `database_id` 填入 `wrangler.toml`（公開 repo 請保留
placeholder，不要把真實 ID commit 進去）。

## 步驟 2：部署 Worker 並設 secrets

```bash
cd relay-worker
wrangler secret put LINE_CHANNEL_SECRET   # LINE channel secret（驗簽）
wrangler secret put POLL_TOKEN            # 自行產生 ≥32 字元隨機權杖
wrangler deploy
```

- ⚠️ **重新部署必須保留既有 secret bindings**：用 API 上傳 script 時
  metadata 要帶 `"keep_bindings": ["secret_text", "secret_key"]`，
  否則上傳會取代全部 bindings、洗掉已設的 secret，webhook 驗簽
  直接失敗（實際發生過）。部署後檢查 secrets 名稱清單，必須含
  `POLL_TOKEN` 與 `LINE_CHANNEL_SECRET`，缺一就停手補設。
- Worker 網址即 `https://<worker-name>.<你的子網域>.workers.dev`（固定不變）。
- 每日 cron 清理已 ack 超過 7 天的事件與舊圖，已寫在 `wrangler.toml`。
- 驗證：帶 `Authorization: Bearer <POLL_TOKEN>` 打 `GET /health`
  應回 `{"ok": true, "unacked": 0, ...}`；不帶權杖應回 401。

## 步驟 3：LINE 官方帳號設定

LINE Developers Console 該 channel：

1. Messaging API 分頁：Webhook URL 填
   `https://<worker-name>.<你的子網域>.workers.dev/webhook`，
   按 **Verify**（應成功；Worker 對空 events 回 200），開啟 **Use webhook**。
2. 開啟 webhook **redelivery**（重送靠 webhookEventId 去重，不會重複回饋）。
3. 開啟 **Allow bot to join group chats**（預設關閉；一個群組只能有
   一個官方帳號）。
4. 關閉自動回應／歡迎訊息等會干擾群組回饋的設定。
5. 把官方帳號邀進目標群組，並告知成員 bot 會讀取對話做投資討論回饋。

## 步驟 4：後端接線

1. 環境變數（由 secret 管理注入，不進 repo）：
   `RELAY_BASE_URL`、`RELAY_POLL_TOKEN`（與 Worker secret 相同）、
   `LINE_CHANNEL_ACCESS_TOKEN`、`BRIEFING_URL`。
2. 啟動後端常駐聆聽（responder／heartbeat）。allowlist 未填前
   fail-closed：訊息不入庫、不回覆。
3. 群組第一則訊息（或 bot join 事件）進佇列後，確認 groupId 是目標
   群組，才寫入 `ALLOWED_GROUP_IDS`／`ALLOWED_USER_IDS`／
   `APPROVER_USER_IDS`。擁有者在新群組下指令可自動綁定；bot 離開
   群組時自動從 allowlist 移除。

## 上線前驗證清單

1. Webhook Verify 通過、簽章錯誤回 401 且不入庫。
2. 群組實測：指令路由正確、閒聊不回饋、@bot 必回應。
3. 重送同一事件不重複回饋（Worker 與後端雙層去重）。
4. 後端離線 10 分鐘期間群組照聊，恢復後事件全數補齊、順序正確。
5. Push 額度計數正確（人數 × 次數），達上限自動擋下。
6. 非 allowlist 群組訊息零入庫。
7. 走使用者實際打法驗證：裸打指令、股名簡稱、回覆在時限內到達。

## 回滾 / 停用

- 最快停用：LINE Console 關閉 Use webhook，或把 bot 移出群組；
  後端停心跳即可，D1 佇列事件保留待處理。
- 完全移除：刪 Worker script 與 D1 資料庫，並輪替／作廢
  `POLL_TOKEN` 與 Channel Secret。
- Secret 外洩疑慮：重新 `wrangler secret put` 換新值，後端 env
  同步更新後重啟。

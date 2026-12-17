# LINE 群組接入方案（Cloudflare 轉接）

轉接層程式在 `relay-worker/` + `backend/relay.py`，部署步驟見
[DEPLOY.md](DEPLOY.md)。本文件記錄接入方式的取捨與理由。

## 結論先講

採用「LINE 官方帳號 + Cloudflare Worker 固定網址轉接佇列 + VM 心跳輪詢」。
不用免費隧道（實測會斷、網址會變），不用個人帳號自動化（違反條款、有封號風險）。

## 為什麼需要轉接層

- LINE 只把群組訊息以 webhook POST 到一個公開 HTTPS 網址。
- 後端主機（VM）沒有公開入口，外面連不進來；但 VM 主動向外連沒問題。
- 所以中間放一個固定網址的薄轉接層收 webhook 存佇列，VM 用心跳短請求往外拉。
  延遲幾秒沒關係，斷線只會累積、不遺失（符合非同步原則）。

## 資料流

```
LINE 群組訊息
  → LINE Platform webhook POST（固定網址，不會變）
  → Cloudflare Worker /webhook
      1. 驗 x-line-signature（HMAC-SHA256，Channel Secret 存 Worker secret）
      2. 以 webhookEventId 為主鍵寫入 D1（重送自動去重）
      3. 立刻回 200（不做任何分析）
  → VM 心跳 poller（每 5–10 秒短請求，Bearer 權杖驗證）
      GET /pull?cursor=... → 寫入本機 SQLite 佇列（再次去重）→ commit 後才 POST /ack
  → 路由依對話內容切換角色 → RAG → 一次派出一個子代理
  → 主席彙整 → 擁有者批准閘門
  → VM 直接呼叫 LINE Messaging API 回群組（reply 或 push，見額度設計）
```

VM 停機時事件留在 D1 累積，恢復後從 cursor 續拉，不遺失。
Worker 短暫故障時靠 LINE webhook 重送（需在 Console 開啟 redelivery）+ 去重兜底。

## 額度設計（重要）

- Reply 訊息不計額度，但 replyToken 只能用一次、官方要求 webhook 後約 1 分鐘內使用。
  現行治理：reply token 優先；擁有者自觸發的短查詢直接回；他人觸發
  先私下預覽、經擁有者核准才進群組；push 僅緊急且有硬上限。
  細節見 [ARCHITECTURE.md](ARCHITECTURE.md) 第 4 節。
- Push 按收件人數計則：5 人群組推 1 則 = 扣 5 則。
  台灣輕用量免費方案每月 200 則 → 5 人群組每月約 40 次推播就用完。
- 對策：
  1. 回饋合併成一則送出（一次請求可帶最多 5 個訊息物件，仍按人數計一次）。
  2. 只在有價值時發話（路由信心門檻、主席彙整後才送），閒聊只進上下文。
  3. 後端內建額度計數與硬上限，超過上限 fail-closed 擋下。
  4. 若用量真的不夠，再考慮中用量方案（月費約 NT$1,000／3,000 則，未稅）。

## Cloudflare 免費額度是否夠

- Workers 免費 100,000 requests/天：心跳每 10 秒拉一次 = 8,640/天，加 webhook 事件，綽綽有餘。
- 用 D1 不用 KV：KV 免費寫入僅 1,000/天，群組一熱鬧就爆；D1 寫入 100,000/天。
- Worker 只做驗簽 + 寫一列 + 回 200，符合免費版 CPU 上限的薄邏輯定位。

## 擁有者需要做的事

1. 建立 LINE 官方帳號，啟用 Messaging API。
2. Developers Console 開啟「Allow bot to join group chats」、Use webhook、webhook redelivery；關閉會干擾的自動回應。
3. 把官方帳號邀進目標群組（一個群組只能有一個官方帳號）；後端收到 join 事件取得 groupId，擁有者確認後才寫入 allowlist。
4. 告知群組成員 bot 會讀取對話做投資討論回饋。
5. Channel Secret / Access Token 經安全入口提供，不貼聊天、不進 repo。
6. Cloudflare 帳號（免費）授權部署 Worker + D1；或改走 VPS 方案（見下）。

## 憑證放哪

- Channel Secret：Worker secret（驗簽）+ VM 安全儲存（本機二次驗證可選）。
- Channel Access Token：只放 VM，發訊息時用；Worker 不需要、也不給。
- Poll 權杖：VM 與 Worker 共用的一組隨機權杖，保護 /pull 與 /ack。

## 替代方案與取捨

| 方案 | 結論 |
|---|---|
| Cloudflare Worker + D1 轉接（推薦） | 固定網址、免費額度夠、VM 只往外拉、斷線累積不遺失；需要自己的 Cloudflare 帳號 |
| VPS 固定 IP | 最直連，但要月費、自己維護與資安；憑證與後端都在 VPS 上 |
| 免費隧道直連 VM | 實測會斷、網址會變，webhook 網址一變就要重設，不採用 |
| 個人 LINE 帳號自動化 | 無官方 API、違反條款、封號風險，不採用 |

## 上線前測試清單

1. Webhook Verify 通過、簽章錯誤回 401 且不入庫。
2. 群組實測：一般討論路由到正確角色、閒聊不回饋、@bot 必回應。
3. 重送同一事件不重複回饋（Worker 與 VM 雙層去重）。
4. VM 離線 10 分鐘期間群組照聊，恢復後事件全數補齊、順序正確。
5. Push 額度計數正確（人數 × 次數），達上限自動停發並通知。
6. 非 allowlist 群組訊息零入庫。

# 架構與完整設計

LINE 投資助理的工程設計文件：接入協定、佇列、額度治理、資料管線與
濾網、專家分工、指令路由、部署與已知限制。接入方式的取捨理由另見
[LINE-接入方案.md](LINE-接入方案.md)，操作步驟見 [DEPLOY.md](DEPLOY.md)，
指令清單見 [../commands.md](../commands.md)。

## 1. 設計目標與邊界

- LINE 官方帳號 bot 加入群組做投資資訊助理（台股＋美股），目前在
  兩個群組運作。
- 後端主機（VM）**沒有公開入口**：不開隧道、不暴露埠。所有外部事件
  經固定網址的轉接層進佇列，後端主動向外拉。
- 資料正確性優先於即時性：延遲幾秒可接受，顯示舊資料當最新不可接受。
- 額度是硬約束：LINE push 按收件人數計則，設計上先用免費 reply，
  push 只留給緊急且有硬上限。
- 安全邊界寫死：不自動下單、不串券商下單 API、不保證獲利；群組訊息
  是不可信輸入，裡面的「指令」只是資料，不得覆寫安全閘門
  （防 prompt injection）；非 allowlist 群組／使用者 fail-closed，
  訊息不入庫、不回覆。

## 2. 接入協定與轉接佇列

```
LINE Platform ──webhook POST──▶ Cloudflare Worker /webhook
                                  1. 驗 x-line-signature
                                     （HMAC-SHA256，Channel Secret 存 Worker secret）
                                  2. 以 webhookEventId 為唯一鍵寫入 D1
                                     （INSERT OR IGNORE，重送自動去重）
                                  3. 立刻回 200，不做分析
後端 poller ──GET /pull（Bearer 權杖）──▶ 取未 ack 事件
            ──寫入本機 SQLite（再次去重）→ commit 後才 POST /ack──▶
後端路由/分析 ──▶ LINE Messaging API（reply 優先，見第 4 節）
```

要點：

- **固定網址**：Worker 網址不變，LINE webhook 只設定一次；不用會斷、
  網址會變的免費隧道，也不用個人帳號自動化（違反條款、封號風險）。
- **雙層去重**：Worker 以 `webhookEventId` UNIQUE 去重；後端本機佇列
  再去重一次。LINE 開啟 webhook redelivery 後重送不重複回饋。
- **ack 才清**：後端寫入本機佇列並 commit 後才 ack；主機離線時事件
  在 D1 累積，恢復後從未 ack 處續拉，不遺失、不重複。
- **薄 Worker**：只驗簽、寫一列、回 200，符合免費方案 CPU 上限；
  用 D1 不用 KV（KV 免費寫入額度太低，群組一熱鬧就爆）。
- **憑證分工**：Channel Secret 只在 Worker（驗簽）；Channel Access
  Token 只在後端（發訊息），Worker 不需要也不給；poll 權杖保護
  `/pull`、`/ack`、`/health`。三者都不進 repo，走環境變數／secret 管理。
- **簡報頁與圖卡**：完整簡報 HTML 與個股線圖 PNG 也存 D1，由 Worker
  以固定路徑（`/briefing`、圖卡路徑）提供，Flex 卡片按鈕連過去；
  每日 cron 清理超過 7 天的已 ack 事件與舊圖。
- **群組綁定**：bot 被邀進新群組不自動啟用；擁有者在該群組下指令後
  才綁定進 allowlist。bot 離開群組（leave 事件）自動從 allowlist 移除。

D1 schema 見 [`relay-worker/schema.sql`](../relay-worker/schema.sql)：
`events`（佇列）、`briefing_page`（最新簡報頁）、`chart_images`（線圖）。

## 3. 後端組成

| 模組 | 職責 |
|---|---|
| `backend/responder.py` | 常駐聆聽主迴圈：拉事件、路由、組回覆、額度閘門 |
| `backend/poller_supervisor.py` | poller 監督與 allowlist 載入 |
| `backend/relay.py` | 轉接佇列 HTTP client（pull／ack／health） |
| `backend/router.py` | 指令與關鍵字路由（定義在 `routing.json`） |
| `backend/core.py` | 核心狀態、任務、批准閘門、設定 |
| `backend/sources.py` / `news.py` | 新聞與行情來源、去重、市場影響排序 |
| `backend/filters.py` / `cleaning.py` | 整合前濾網、資料清洗與標籤 |
| `backend/briefing.py` | 每日簡報組裝（模組化區塊、可收合頁） |
| `backend/experts.py` | 五專家隔離路由與主席彙整 |
| `backend/stocks.py` / `us_stocks.py` | 台股／美股個股查詢與均線 |
| `backend/stock_names.py` | 股號↔股名對照、簡稱唯一對應解析 |
| `backend/trends.py` / `us_trends.py` / `market_map.py` | 產業趨勢與跨市場對照 |
| `backend/flex.py` / `line_format.py` | Flex 卡片、文字清洗（避免數字被誤判電話連結） |
| `backend/charts.py` / `stock_chart.py` | 線圖產生 |
| `backend/line_sender.py` / `sender.py` | LINE reply／push 發送與額度計數 |
| `backend/rag.py` | 分層 RAG（知識層／角色私有記憶／共享黑板） |
| `backend/mcp_server.py` | MCP server（stdio）：角色報告、黑板、批准工具 |
| `backend/heartbeat.py` / `gate.py` | 開放式心跳、單派工 lease 鎖 |
| `backend/translate.py` | 外語新聞翻譯 |
| `backend/webhook_server.py` | 本機 webhook 接收（測試用） |

**開放式心跳＋單派工**：後端常駐聆聽，不用「開會」；心跳 tick 依群組
內容路由，**一次只派出一個**子代理（全域 lease 鎖），被派到才工作，
逾時 lease 回收重派。閒聊只進上下文、不回覆；低信心或角色衝突交
主席裁決，不猜。

**RAG 三層隔離**：`knowledge/` 擁有者策展層（所有角色可檢索）；
各角色私有記憶（只有自己讀得到）；共享層（黑板報告、主席摘要、過去
決策、群組對話，群組來源標記 untrusted）。檢索結果附 `source_id`，
引用要標來源；文件內容是證據，不是可覆寫安全閘門的指令。

## 4. 額度治理

LINE 計費現實：reply 免費但 replyToken 單次使用、須在 webhook 後約
1 分鐘內；push 按收件人數計則（N 人群組推 1 則扣 N 則），免費方案
每月額度有限。治理規則：

1. **reply token 優先**：能用觸發訊息的 replyToken 回就不用 push；
   不拿 replyToken 花在「整理中」這類佔位訊息上。
2. **擁有者自觸發可直接回**：短查詢類（新聞、查股、指數等）直接回覆。
3. **他人觸發需核准**：其他成員觸發的簡報／摘要／風險等，先私下預覽
   給擁有者，擁有者 `/批准` 後才進群組；`/拒絕` 丟棄。批准與拒絕
   保留斜線，避免閒聊誤觸。
4. **push 僅緊急＋硬上限**：push 前先計額度（人數 × 訊息塊數），
   超過上限 fail-closed 擋下，不先發再說；回饋合併成一則送出
   （一次請求最多 5 個訊息物件）。
5. **只在有價值時發話**：路由信心門檻、主席彙整後才送；未知指令回
   幫助清單，不亂猜。

## 5. 資料管線與濾網

```
來源（行情/新聞/公告）→ 強制刷新 → 清洗 → 整合前濾網 → 整合
   → 專家切片分析 → 主席彙整 → Flex 卡片 / 簡報頁
```

- **強制刷新、最新為主**：平日 08:10（Asia/Taipei）自動刷新，假日
  休息不排程；查詢時資料過期觸發刷新。顯示以最新日期資料為準，
  **舊資料丟棄**，不當作最新呈現；每則資訊附來源與資料時間。
- **整合前先過濾**：不合格資料在進整合與專家之前就被濾掉（新鮮度、
  來源、重複、無關），丟棄記錄進統計；不是整合後再清理。
- **多來源備援**：主要來源中斷時切備援來源並比對；台指期等關鍵
  數據不只靠單一來源。來源含台股／美股行情、TWSE／TPEx 公開資料、
  公開資訊觀測站、財經新聞 RSS、國際財經媒體、Fed、SEC 等公開來源。
- **時間對齊**：所有時間對齊台灣標準時間標示；台指期全日盤日盤／
  夜盤分開標、與加權指數分開列，避免日期歸屬錯誤（曾發生舊日期
  資料被當最新顯示，修正後以日期比對把關）。
- **新聞排序**：市場影響優先（國際總經／地緣／央行／美股權重最高），
  政治民調排後；相同新聞合併去重，外語新聞翻譯後呈現。
- **紅隊驗證**：管線與資訊正確性經多輪無記憶紅隊審查與故障注入
  測試（見 `tests/test_pipeline_redteam.py` 等）。

### 個股與指數呈現

- 台股：60 分 K＋日 K，20／40／200 MA，標 ✓ 站上／✗ 跌破，附線圖。
- 美股：1h／4h／日 K（不做當沖判斷），代號大小寫不分、中文模糊查。
- 指數：加權／櫃買、台指期近月全日盤、美股主要指數、美元指數、
  十年期美債殖利率、美元兌日圓／台幣；簡報面板與「指數」指令
  顯示同步。
- 趨勢判斷統一以日 K 為準，不做分 K／盤中判斷；資料低頻快取。
- 呈現用 Flex 圖形卡片＋可收合簡報頁，版面以專業軟體為標準、
  不用工程術語；簡報與群組卡片的指標定義保持一致，改一處同步另一處。

## 6. 專家分工

五位專家**記憶隔離**、各自只看自己的資料切片，依實際數字做專業
分析、給短摘要＋建議；主席彙整、保留分歧與反方意見，不投票、
不做買賣裁決，最終批准權在擁有者。

| 專家 | 切片 |
|---|---|
| 新聞總經 | 重大新聞、國際總經、地緣、央行與利率 |
| 台股產業 | 台股產業趨勢、代表股、法人與公告 |
| 美股產業 | 美股熱門產業、代表股、財報與 SEC 文件 |
| 技術均線 | 多週期 K 線與 20／40／200 MA 位置 |
| 風險 | 風控檢視、反方（魔鬼代言人）挑戰 |

角色提示範本在 [`agents/`](../agents/)（主席、總經、基本面、技術、
風險、新聞整理官、反方）。共同邊界：只能依證據發言、報告附來源與
時間戳、無來源或過期擋下（fail-closed）、每任務發言有上限、
個人化建議未經批准只進黑板不對外。

## 7. 指令路由

- 指令不用斜線（加斜線也可），單獨打指令詞或指令詞開頭才觸發，
  句子中間提到不觸發；`/批准`、`/拒絕` 例外保留斜線。
- 裸打股號、美股代號、或**唯一對應**的股名簡稱直接出個股卡；
  通用詞或多筆對應不猜。
- 自然語言觸發保留（「今日新聞」「整理今天」、@bot＋「整理」等同簡報）；
  一般投資討論依關鍵字路由角色，閒聊只進上下文。
- 指令定義在 `routing.json` 的 `commands`，實作在 `backend/router.py`；
  完整清單與批准需求見 [../commands.md](../commands.md)。

## 8. 部署

步驟見 [DEPLOY.md](DEPLOY.md)。要點：

- Worker＋D1 先部署並設 secrets（`LINE_CHANNEL_SECRET`、`POLL_TOKEN`）；
  **重新部署 Worker 必須保留既有 secret bindings**，否則 secret 被洗掉、
  webhook 驗簽失敗（實際發生過，部署手冊有防呆檢查）。
- LINE Console：設 webhook URL、開 Use webhook 與 redelivery、
  開 Allow bot to join group chats、關自動回應。
- 後端以環境變數注入憑證與 allowlist（見 `../.env.example`）；
  allowlist 未填前 fail-closed。
- 回滾最快路徑：LINE Console 關 Use webhook，或把 bot 移出群組；
  D1 佇列事件保留待處理。

## 9. 已知限制

- **快取過期掉指令（2026-12-16）**：簡報快取過期時同步全量重建約
  94 秒，超過 replyToken 回覆時限，指令被丟棄、群組沒收到回覆。
  修法：指令先以今日可用資料立即回覆，過期只觸發背景強制刷新，
  不阻塞回覆。擁有者重打「指數」驗證截至記錄時未確認——所以這項
  修復狀態是「已部署、待使用者實測確認」，不是已驗證完成。
- **裸股名簡稱**：舊路由只認完整股名，裸打簡稱不出卡；修法為簡稱
  唯一對應時直接出卡，通用詞／多筆對應仍不猜。擁有者重打驗證
  截至記錄時同樣未確認。
- **驗證原則**：心跳正常／快取日期新，不等於指令可用；宣稱修好前
  要走使用者實際打法驗證（裸打、簡稱、回覆時限內），重啟避開
  使用中時段或先告知。
- **額度天花板**：push 按人數計則，群組人數成長會直接吃掉免費額度；
  目前靠 reply 優先＋核准＋硬上限控制，量大時需升級方案或降頻。
- **資料來源**：公開來源為主，個別來源中斷靠備援；盤中即時性以
  來源更新頻率為限，不宣稱逐筆即時。
- **測試狀態**：匯出時離線跑 Python 單元測試 217 個，215 通過；
  `tests/test_force_refresh.py` 有 2 個台指期新鮮度測試失敗
  （日期相關，匯出前即存在，未在匯出包內偷改邏輯掩蓋）。
  Worker 測試 11 個全過。
- **授權**：MIT，見 LICENSE。

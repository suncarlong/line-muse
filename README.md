# LINE 投資助理（胖橘小幫手）

一個加入 LINE 群組的投資資訊助理：LINE 官方帳號 bot 在群組裡接收指令，
後端整理台股／美股新聞、指數、產業趨勢與個股均線，用圖形化 Flex 卡片
與可收合的簡報頁回覆。設計重點不是「即時聊天」，而是**資料正確性與
額度治理**：資料強制刷新、舊資料丟棄、整合前先過濾、回覆先走免費的
reply token、他人觸發的內容經擁有者核准才進群組。

> 本專案為資訊整理工具，**非投資建議**：不自動下單、不串接券商下單
> API、不保證獲利。每則資訊附來源與時間，缺資料標「資料不足」，不編造。

## English summary

A LINE official-account bot that joins private groups as an investment
information assistant for Taiwan and US markets. A Cloudflare Worker at a
fixed URL verifies LINE webhook signatures and queues events in D1; the
backend host (no public ingress) pulls events outward, deduplicates,
routes commands, refreshes market/news data through a pre-integration
filter, runs five memory-isolated expert roles (news/macro, Taiwan
industry, US industry, technical moving averages, risk) whose short
numeric analyses are synthesized by a chair, and replies via the LINE
Messaging API. Quota governance: reply tokens first (free, single-use),
owner-triggered queries answer directly, other members' triggers need
owner approval after a private preview, and push messages are reserved
for emergencies under a hard cap. Data rules: forced refresh, newest
date wins, stale data is discarded rather than shown as current,
multi-source fallback with Taiwan-time alignment. See
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the full design
(Chinese).

## 功能一覽

群組裡直接打指令，不用斜線（完整清單見 [commands.md](commands.md)）：

| 指令 | 功能 |
|---|---|
| `簡報` | 今日簡報：重點新聞、產業與指數趨勢，附完整簡報頁連結（需擁有者批准） |
| `新聞` | 重要新聞整理（國際優先、相同新聞合併、市場影響排序） |
| `查 <股號/代號/股名>` | 台股 60 分＋日 K、美股 1h／4h／日 K 均線（20／40／200 MA）與線圖卡 |
| `台股` / `美股` | 產業趨勢與代表股 |
| `對照` | 跨市場產業對照（台／美／日／韓同產業強弱） |
| `指數` | 加權／櫃買、台指期全日盤（日盤＋夜盤分開標）、美股主要指數、美元指數、十年期美債殖利率、美元兌日圓／台幣 |
| `專家` | 五位專家分區卡片（各自短摘要＋建議，可單看一位） |
| `摘要` / `風險` | 群組討論整理／風控檢視（需擁有者批准） |
| `/批准` / `/拒絕` | 擁有者核准或拒絕待發內容（保留斜線避免誤觸） |

裸打股號（如 `2330`）、美股代號（大小寫不分）、或唯一對應的股名簡稱
也會直接出個股卡；通用詞或多筆對應不猜。

## 架構速覽

```
LINE 群組 ──webhook──▶ Cloudflare Worker（固定網址，驗簽）
                          │ 寫入 D1 佇列（webhookEventId 去重）
                          ▼
後端主機 ◀──往外拉 pull/ack──┘
   │ 指令路由 → 資料管線（強制刷新→濾網→多來源備援）→ 五專家/主席
   │ 額度閘門（reply 優先、核准、push 硬上限）
   └──▶ LINE Messaging API 回覆群組（Flex 卡片＋簡報頁）
```

後端主機沒有公開入口、不開隧道；Worker 只做驗簽＋入佇列＋回 200，
分析全在後端。主機離線時事件在 D1 累積，恢復後續拉不遺失。
完整設計見 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)，接入取捨見
[docs/LINE-接入方案.md](docs/LINE-接入方案.md)，部署見
[docs/DEPLOY.md](docs/DEPLOY.md)。

## 目錄

```
backend/        後端（路由、資料管線、濾網、專家、Flex 卡片、sender、MCP server）
agents/         角色提示範本（主席、總經、基本面、技術、風險、新聞、反方）
relay-worker/   Cloudflare Worker + D1 轉接佇列（含 schema 與測試）
templates/      每日簡報頁範本
knowledge/      RAG 知識層目錄約定（放自己的文件，勿放憑證）
tests/          單元測試（離線、假資料）
commands.md     群組指令集
config.example.json / routing.json   設定與路由範例（allowlist 預設空＝fail-closed）
docs/           架構、接入方案、部署手冊
```

## 快速開始（本機測試，不連真實 LINE）

需求：Python 3.11+（後端僅用標準函式庫）；Worker 測試需 Node.js。

```bash
# 後端單元測試（離線、假資料，不連線、不發訊息）
python3 -m unittest discover -s tests -v

# Worker 測試
cd relay-worker && npm test
```

接真實 LINE 前先讀 [docs/DEPLOY.md](docs/DEPLOY.md)；所有憑證走環境
變數或 secret 管理（見 [.env.example](.env.example)），**不要**把真實
token、群組 ID、使用者 ID 寫進 repo。allowlist 未填前系統 fail-closed：
非核准群組／使用者的訊息不入庫、不回覆。

## 資料與正確性原則

- **強制刷新、最新為主**：平日 08:10（Asia/Taipei）自動刷新，假日休息；
  顯示以最新日期資料為準，舊資料丟棄而非當作最新。
- **整合前先過濾**：來源資料先過濾網（新鮮度、來源可信度、去重、
  市場影響權重）才進整合與專家分析，丟棄有記錄。
- **多來源備援＋時間對齊**：主要來源中斷時切備援；台指期日／夜盤與
  加權指數分開標示，時間一律對齊台灣標準時間並標資料時間。
- **專家依數字分析**：五位專家記憶隔離、各自切片，結論要有實際數字
  支撐，不官腔泛談；主席彙整並保留分歧與反方意見。

## 已知限制

誠實列出，細節見架構文件「已知限制」：

- 2026-12-16 曾因簡報快取過期、同步重建約 94 秒超過回覆時限而掉指令；
  修法為先以今日可用資料立即回覆、過期只觸發背景強制刷新。擁有者重打
  驗證截至記錄時未確認。
- 裸打股名簡稱只有唯一對應時才出卡，通用詞／多筆對應不猜。
- 目前在兩個群組運作；新群組需擁有者在該群組下指令才自動綁定。
## 授權

MIT，見 [LICENSE](LICENSE)。

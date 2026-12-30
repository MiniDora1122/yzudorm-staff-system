![宿舍工讀生系統｜排班、出勤、值班日誌與月報](docs/dorm-schedule.svg)

<h1 align="center">大專校院宿舍工讀生系統</h1>
<p align="center">Dormitory Student Worker Management System</p>
<p align="center">
  <a href="#快速開始"><b>快速開始</b></a> ·
  <a href="#系統特色">功能總覽</a> ·
  <a href="#離線授權">系統授權</a> ·
  <a href="#正式部署">部署</a> ·
  <a href="#主要更新沿革">更新紀錄</a> ·
  <a href="#文件索引">文件索引</a>
</p>

管理員在月曆上依地點安排人力，工讀生從手機查看已發布的班表、申請換班，並在下班時填寫工作日誌。月底，管理員可對照打卡紀錄核定計薪時數，匯出個人月報或全體每日時數表。網頁採繁體中文與英文並列。

| 開始使用 | 操作入口 |
| --- | --- |
| Windows 主機 | [Launcher 首次安裝](portable-windows-launcher/FIRST_USE.md) · [匯入授權](#離線授權) · [設定反向代理](portable-windows-launcher/XAMPP_GUIDE.md) |
| 值班櫃檯 | [安裝打卡終端](attendance-terminal/README.md) · [設定昨日日誌寄送](#昨日日誌寄送) |
| 系統維護 | [備份與復原](#備份與復原) · [安全更新](deployment/GIT_UPDATE_GUIDE.md) · [測試](#測試) |
| 開發人員 | [系統架構](#系統架構) · [專案結構](#專案結構) · [核心業務規則](#核心業務規則) |

> [!IMPORTANT]
> **首次安裝或升級前，請確認站台授權。** 缺少公鑰或有效授權時，系統會進入受限模式。請先安排打卡替代流程，並參閱[離線授權指南](deployment/LICENSING.md)。

## 系統特色

| 模組 | 已實作能力 |
| --- | --- |
| 排班管理 | FullCalendar 月曆／清單、動態地點泳道、地點與班別 CRUD、單筆與每週重複排班、CSV 批量匯入、批量刪除、草稿與正式發布、月份排班鎖定 |
| 排班檢核 | 人員時段重疊、同地點多人二次確認、每日工時、連續工作天數、可設定週界線與每週時數限制、例外國籍與不限時數期間、可排／不可排時段提醒 |
| 請假與換班 | 申請人原因必填、同儕回覆、管理員最終審核、衝突預檢、交易式核准、狀態歷程與月曆標示 |
| 出勤管理 | Windows 打卡終端、學生證／線上帳號打卡、離線刷卡補傳、漏刷與遲到事由、出勤補正、計薪時數核對 |
| 工作日誌 | 工讀生及值班／保全日誌、送審與退回修訂、操作歷程、管理員內部備註與提及、分頁查詢、CSV 匯出與 Outlook 日報 |
| 人力配置 | 學生群組、缺員／人力需求、指定全部學生／群組／個別學生開放、申請與核准 |
| 帳號與名冊 | 多管理員、工讀生帳號、臨時密碼、首次登入強制改密碼、名冊多欄排序、帳號封存與復原 |
| 證件管理 | 外籍生居留證正反面、工作證 1–2 頁、加密私有保存、管理員欄位與影像併同審核、退回補件、效期提醒、保存期限與排程清理 |
| 薪資與報表 | 即時工時／薪資試算、有效日最低工資、勞健保與雇主成本設定、月報、每日時數矩陣、排班／薪資／流程／證件報表 CSV 或 XLSX |
| 通知中心 | 依「未完成／已完成」管理；開啟或刷新儀表板與通知中心時即時核對，其他頁面讀取既有通知 |
| 維運與稽核 | 來源 IP、User-Agent、route、動作與安全摘要、設定前後差異、自動驗證備份、隔離式復原演練、Windows Launcher 與 Watchdog |
| 系統授權 | 離線驗證、限期免綁定或單站授權、到期提醒與匯入紀錄 |

> OCR 已依實際使用需求移除。證件資料由工讀生對照完整影像填寫，再由管理員人工核對，系統不會以辨識結果自動覆寫正式資料。

## 角色與功能

<details>
<summary><strong>管理員、工讀生、值班／保全與打卡終端的操作範圍</strong></summary>

### 管理員 Admin

- 從儀表板優先查看待辦通知、證件效期、今日與明日值班資訊。
- 建立、編輯、發布、匯入、重複安排或批量刪除排班。
- 管理動態工作地點、班別、國籍、排班政策與最低工資生效資料。
- 審核請假、換班、缺員申請、證件與出勤異常。
- 維護學生群組、工讀生及其他管理員帳號，並封存或復原帳號。
- 核對排班時數、出勤結果與計薪時數，匯出管理報表。
- 審核、退回、結案或作廢工作日誌，查閱單篇操作歷程，並管理昨日日誌寄送。
- 查詢安全事件、操作稽核、設定變更差異、備份及復原演練結果。

### 工讀生 Student

- 首頁查看近期 5 筆排班、本月時數、薪資試算與未完成提醒。
- 月曆預設顯示「我的班表」，也可查看其他工讀生已發布的公開班表；草稿不會曝光。
- 提出請假、承接或互換班別，並追蹤同儕與管理員處理進度。
- 填寫可排班／不可排班時段；若管理員排入衝突時段，系統提醒但允許管理員確認後繼續。
- 查看可申請的缺員需求、送出或取消申請。
- 維護聯絡資料、修改密碼、上傳個人證件及查看退回原因。
- 登錄學生證、查看個人出勤、填寫遲到或漏刷原因。
- 在下班打卡時填寫工作日誌，也可從「我的工作日誌」補齊待確認的卡別或日誌。

### 值班／保全 Duty Staff

- 建立指定日期及班次的日誌草稿，送出審核，並查看自己的審核結果與歷程。
- 收到退回後可依備註修訂並重新送出。管理員內部備註及提及只對管理員可見。

### 打卡終端 Attendance Terminal

- 以獨立 Windows 程式連接鍵盤模擬讀卡機，支援學生證與在線帳號打卡。
- 使用 Windows DPAPI 保護本機設定與離線刷卡資料。帳號打卡需在線，密碼只在記憶體使用。
- 新版首次啟動會清理舊版已完成事件的請求內容，保留尚未同步的刷卡紀錄。無法讀取的單筆會隔離，後續刷卡可繼續同步。
- 終端顯示待傳、拒收及無法讀取的筆數。中央收到健康回報後，管理員可在儀表板和打卡設定查閱。
- HTTPS 模式支援短效註冊碼；隔離內網的 `ENCRYPTED_HTTP` 模式使用一次性、限時且受密碼保護的 `.dormclock` 註冊包。
- 每台裝置採獨立密鑰。HTTPS 模式搭配請求簽章，`ENCRYPTED_HTTP` 模式以 AES-256-GCM 保護請求與回應。中央也會驗證時間、請求識別、裝置狀態及選配的 CIDR。
- 回報電腦名稱與網路介面識別資料供管理員核對；MAC 位址僅作輔助識別，不能視為不可偽造的身分憑證。

詳細安裝方式請見 [打卡終端說明](attendance-terminal/README.md)。

</details>

## 核心業務規則

### 排班

- 同一工讀生不可出現在重疊時段。
- 同一地點、同一時段可安排多人，但管理員必須明確二次確認。
- 管理員可在「設定 → 排班設定 → 每日時數限制」設定所有工讀生的單一班別及每日合計上限（預設啟用 8 小時，可設 0.5–24 小時，每次增減半小時）。設定變動保留既有排班，新增時會計入當天各地點已排時數。停用每日限制後，每週限制、時間重疊與最多連續工作 5 天等規則仍適用。
- 每週工時限制可完全開關，週起始日、上限、適用國籍、例外國籍與寒暑假等不限時數期間均可由管理員設定。
- 「法規每週限制」與「薪資」皆以班別實際設定時數為準，不以畫面文字推算。
- 每週重複系列採全有或全無交易；可刪除單筆、本筆及後續，或整個系列。
- 新排班可先保存為草稿；學生端及正式班表只顯示已發布排班。
- 月份鎖定與薪資試算分開。鎖定後仍可查看薪資試算及核對計薪時數，部分出勤補正則須先解鎖。
- 所有關鍵驗證由後端執行；前端提示只用於改善操作體驗。

### 請假與換班

- 申請者必須填寫請假或換班原因；被邀請承接／交換的對象不需另填原因。
- 學生送出換班、受邀者接受及管理員核准時都會重新檢查班表所有權與衝突。
- 核准請假不會靜默刪除歷史排班，而是保留申請與缺員狀態。
- 換班核准以單一資料庫交易更新，任何步驟失敗都不留下半套資料。

### 外籍生文件

- 非臺灣籍工讀生須上傳證件。每週工時的國籍例外設定只影響排班檢核。
- 居留證需上傳正面及反面；工作證第 1 頁必填、第 2 頁選填。
- 工讀生完成必要文件上傳後即可使用系統，不需等待管理員核准；審核狀態與補件要求仍會持續顯示於通知中心。
- 管理員審核居留證時須核對證號與截止日；審核工作證時須核對開始日與截止日。
- 退回必須填寫原因，工讀生修正後可重新送審。

### 工時與薪資

- 預設以班別設定時數計算；已有管理員確認的出勤計薪時數時，以確認值為準。
- 最低工資使用具生效日的資料表，讓跨年度排班依當時有效標準計算。
- 管理員可設定時薪、投保級距及雇主負擔費率；工讀生只看到個人預估稅前工資。
- 學生端金額明確標示為「尚未扣除勞健保之試算參考」，不得取代正式薪資單或主管機關申報結果。

## 系統架構

```mermaid
flowchart LR
    A[管理員／工讀生／值班保全瀏覽器] --> B[Apache HTTPS Reverse Proxy]
    T[Windows 打卡終端] -->|HTTPS 或隔離內網加密 API| B
    B --> C[Waitress + Flask]
    C --> D[RBAC / CSRF / Server-side Session]
    C --> E[SQLAlchemy]
    E --> F[(SQLite 開發／單機部署)]
    E -. DATABASE_URL .-> G[(PostgreSQL 可切換)]
    C --> H[加密私有文件儲存]
    I[APScheduler 維護工作] --> C
    I --> J[通知同步／文件清理／備份復原演練／排程寄送]
```

| 層級 | 技術與設計 |
| --- | --- |
| Backend | Python、Flask、Blueprint、Jinja2、service modules |
| Authentication | Flask-Login、伺服器端 session、Argon2 密碼雜湊 |
| Data | SQLAlchemy、Flask-Migrate／Alembic、SQLite；可由 `DATABASE_URL` 切換 PostgreSQL |
| Frontend | Bootstrap 5、Bootstrap Icons、FullCalendar、Vanilla JavaScript；第三方靜態檔已置於本機 |
| Scheduling | APScheduler 執行通知、文件清理、備份、復原演練與日誌排程寄送 |
| Production | Windows、Waitress、XAMPP Apache reverse proxy、Launcher、Watchdog |
| Testing | pytest，涵蓋權限、排班、工作流程、文件、報表、打卡、安全及部署 |

## 快速開始

### 開發環境需求

- Windows PowerShell
- Python 3
- Git

```powershell
git clone https://github.com/MiniDora1122/yzudorm-staff-system.git
Set-Location yzudorm-staff-system

py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt

Copy-Item .env.example .env
# 開啟 .env，至少替換 SECRET_KEY；正式環境另須檢查所有安全設定。

python -m flask --app wsgi.py db upgrade
python -m flask --app wsgi.py seed
python -m flask --app wsgi.py run --debug
```

瀏覽器開啟 <http://127.0.0.1:5000>。Demo 帳號僅供本機測試，完整操作仍需[有效站台授權](#離線授權)。

### Demo 帳號（僅限開發）

| 角色 | 帳號 | 密碼 |
| --- | --- | --- |
| 管理員 | `admin` | `AdminDemo!2026` |
| 工讀生 | `student1` | `StudentDemo!2026` |
| 工讀生 | `student2` | `StudentDemo!2026` |

正式環境不得執行 demo seed，也不得沿用上述帳號或密碼。

### Windows 圖形化啟動

不熟悉命令列的部署者可使用 `portable-windows-launcher/DormStaffLauncher.exe` 完成環境檢查、資料庫 migration、首次管理員建立、啟停服務、安全更新及備份。第一次使用前請閱讀 [Launcher 首次使用說明](portable-windows-launcher/FIRST_USE.md)。

## 離線授權

1. 管理員登入後，從「設定 → 系統授權」或 Launcher 的「系統授權」開啟授權頁。
2. 確認授權類型。**免綁定授權**有期限，適用於配置相同簽發公鑰的站台。**單站授權**綁定安裝識別碼，可設定期限或永久使用。
3. 匯入簽發者提供的 `.lic` 檔並確認。核對站台顯示的版本與期限，無須重啟。續期時需匯入較新的版本。

截止日依臺灣時間計算，當天仍可使用。到期前請同步各終端的離線刷卡紀錄。到期後一般服務暫停，管理員仍可登入、匯入授權、備份及匯出月時數與每日時數表。

> [!WARNING]
> **移機時需另外保存授權狀態。** 業務備份未涵蓋完整授權資料。請在停機後另行備份 `instance/license/` 和 `app/license_public.txt`。原站移機與新站簽發流程請見[授權維護指南](deployment/LICENSING.md)。

## 正式部署

正式環境建議使用：

```text
Client ──HTTPS──> XAMPP Apache ──loopback──> Waitress ──> Flask
```

- 不要使用 Flask development server 對外服務。
- Waitress 應只監聽 loopback，由 Apache 提供 HTTPS、反向代理及 forwarded headers。
- 只有在代理無法被繞過、且 Apache 會覆寫外部 forwarded headers 時，才能啟用 `TRUST_PROXY`。
- 純 HTTP 無法防止帳密或 Cookie 被同網段攔截；若暫時沒有憑證，只能在隔離且受信任的內網使用，並依指南套用最嚴格的可行限制。
- `instance/`、資料庫、文件、密鑰、備份與 `.env` 不得提交至 Git。

完整步驟：

- [Windows／XAMPP 正式部署](deployment/DEPLOYMENT_WINDOWS_XAMPP.md)
- [XAMPP、X-Forwarded-For 與 HTTP 安全設定](portable-windows-launcher/XAMPP_GUIDE.md)
- [Private Git 安全更新與失敗復原](deployment/GIT_UPDATE_GUIDE.md)
- [HTTP 搬移與 seed 復原](deployment/HTTP_MIGRATION_AND_SEED_RECOVERY_ZH_TW.md)

更新已部署的打卡系統時，先備份中央資料，使用 Launcher 或部署流程套用資料庫 migration。各台終端關閉打卡程式後，再替換新版 `DormAttendanceKiosk.exe` 並從打卡 Launcher 啟動。重啟後可在中央「設定 → 打卡設定」確認終端回報。應保留各台終端的本機資料目錄及離線佇列。

## 昨日日誌寄送

管理員從「工作日誌審核 → 昨日日誌寄送」進入，可維護模板、寄件信箱、收件人和群組，再選擇 To、Cc 或 Bcc。Email 的 HTML 內文表格固定使用班別、填寫人、工作內容三欄。日期與筆數列在表格上方。

手動預覽可按「複製內文並開啟 Outlook」。Outlook 會預填主旨、To 及 Cc。請貼上日報表格、確認寄件帳號，並依預覽補填 Bcc 後自行寄出。這個操作使用目前登入 Outlook 的信箱，不需要設定應用程式代寄授權。

<details>
<summary><strong>設定 Microsoft Graph 排程寄送與信箱授權</strong></summary>

1. 執行資料庫 migration 後，從正式 HTTPS 網址開啟「寄件信箱管理」。請元智資服處在 Microsoft Entra 註冊單一租戶的 Web 應用程式，登記頁面顯示的完整 Web 回呼網址，允許 Microsoft Graph 的委派權限 `User.Read`、`Mail.Send`，並允許登入時請求 `offline_access`。 [Microsoft Graph 委派授權文件](https://learn.microsoft.com/zh-tw/graph/auth-v2-user)
2. 在同一頁的「設定 Microsoft 應用程式」填入租戶 ID、應用程式 ID、應用程式密鑰值並儲存。這是全系統共用的一次性設定。更換租戶或應用程式 ID 時，各信箱須重新登入，輪換同一應用程式的密鑰可沿用既有授權。舊版的環境變數仍可讀取，網頁儲存後以網頁設定為準。
3. 在「新增寄件信箱」直接輸入元智 `@saturn.yzu.edu.tw` 的主要郵件地址。儲存並按「使用 Microsoft 登入」，同意代寄權限。回到管理頁顯示「已連結」後，即可在同一頁寄出只含範例文字的測試信。
4. 確認名單後可啟用每日排程，並選擇管理員審核或直接寄送。系統依伺服器維護排程的檢查間隔執行，需要維護排程保持啟用。當天可在服務恢復後執行錯過的時間；跨日後舊批次僅可查閱。補登可於當天用「尚未寄給本次所有收件人」建立補充批次。

「已交由 Outlook 處理」代表 Graph 已接受寄送要求。若結果待確認，先核對 Outlook 寄件備份，再於批次頁確認結果。

登入授權的更新權杖和網頁設定的應用程式密鑰均以伺服器 `SECRET_KEY` 衍生的金鑰加密。若輪換 `SECRET_KEY`，需重新儲存應用程式密鑰並重新連結信箱。若撤銷 Microsoft 授權或校方要求再次登入，從寄件信箱管理重新連結即可。

</details>

## 安全與隱私

- 密碼使用 Argon2 雜湊，不儲存或記錄明文密碼。
- 登入成功後更換 server-side Session ID；Cookie 使用 `HttpOnly`、`SameSite`，正式 HTTPS 環境啟用 `Secure`。
- 登入失敗依帳號與來源 IP 套用時間窗限流。
- 瀏覽器的狀態變更表單使用 CSRF 防護。管理員、工讀生與值班／保全權限由後端驗證，打卡 API 使用裝置認證。
- 回應包含 CSP 與其他安全標頭；正式部署仍須由 HTTPS 提供傳輸層保護。
- 稽核記錄保存時間、操作者、IP、User-Agent、HTTP method、route、動作、安全摘要及設定前後差異。
- 完整證號、密碼與證件影像不得寫入應用程式或稽核記錄。
- CSV 與 XLSX 將使用者提供的文字欄位與系統合計公式分開處理，避免開啟報表時把日誌、姓名等輸入當成公式。
- 證件移除 EXIF、重新編碼後以 Fernet 加密，保存於非 `static` 私有路徑；下載時重新驗證登入者與權限。
- 文件主金鑰與備份不一致時拒絕啟動，避免使用錯誤金鑰造成不可逆資料損失。
- 打卡裝置的 IP、電腦名稱及 MAC 僅作裝置核對線索；任何單一網路識別值都不能取代密鑰驗證。

安全相關環境變數與建議值請以 [.env.example](.env.example) 及 [.env.production.example](.env.production.example) 為準。

## 備份與復原

- 管理員可選擇「每隔 1–168 小時」或「每天固定時間」自動備份。
- SQLite 使用 online backup API 產生一致性快照，並與應用程式內文件異動協調，降低資料庫與文件跨時間點不一致的風險。
- 備份完成後驗證 manifest、每個檔案的 SHA-256、SQLite `PRAGMA integrity_check`。
- 額外逐筆確認 `StaffDocument.storage_key` 的檔案存在、可解密，且解密內容雜湊符合 metadata。
- 復原演練會在隔離暫存目錄還原副本，執行 migration、測試登入及受權限保護的報表下載，並驗證證件與已保存的 Outlook 授權資料可解密。
- 備份結果、驗證錯誤與演練結果可由管理員查詢並留存稽核。

手動執行備份及演練。請將範例 ID 換成有效的管理員使用者 ID。

```powershell
python -m flask --app wsgi.py backup-run --actor-user-id 1
python -m flask --app wsgi.py backup-drill --actor-user-id 1
```

啟用自動備份後，系統每 30 天以最近成功的備份執行一次隔離復原演練。失敗後隔天重試。亦可透過「系統維運」或上述指令立即執行。演練在暫存副本上驗證 migration、登入、報表及解密，並停用背景排程。

正式環境應將 `AUTOMATIC_BACKUP_DIR` 設於另一顆受保護磁碟或外部備份系統。同一硬碟內的副本只能處理誤刪，無法防範磁碟故障、勒索軟體或整機遺失。

管理員可在「系統維運 → 定期自動驗證備份」新增並切換備份目錄。輸入備份主機上的絕對路徑，例如 `E:\DormStaffBackups`。上層目錄須存在，最後一層由系統以私人存取權限建立。儲存成功後，新目錄會保留在下拉清單，無須重啟服務。主機仍可用 `AUTOMATIC_BACKUP_ALLOWED_DIRS` 登記既有目錄。

切換後，已啟用的排程會在下一輪建立備份並演練。停用排程時可在同頁手動備份，再從該筆紀錄執行演練。歷史檔案保留原位。搬到另一台主機時，請重新確認備份目錄。

## 測試

```powershell
python -m pytest tests -q
```

測試套件涵蓋：

- 登入、Session、限流、RBAC、CSRF 與稽核。
- 單筆／重複／匯入排班及各類工時、衝突與併發保護。
- 請假、換班、通知、學生群組、缺員與月份鎖定。
- 證件權限、加密、清理、備份完整性及復原演練。
- 出勤終端、離線事件、裝置管理、核對與計薪時數。
- 月報、每日時數表、薪資與其他匯出內容。
- 值班日誌審核、過期審核畫面保護、搜尋分頁、Outlook 預覽與寄送狀態。
- Windows 部署、Launcher、Watchdog 與資料搬移腳本。

每次更新建議至少執行：

```powershell
python -m pip install -r requirements-dev.txt
python -m flask --app wsgi.py db upgrade
python -m pytest tests -q
```

正式環境更新請優先使用 Launcher 或 [安全更新流程](deployment/GIT_UPDATE_GUIDE.md)，讓更新前備份、migration、測試及失敗回復依固定順序執行。

## 專案結構

```text
.
├─ app/
│  ├─ admin/              # 管理員路由：排班、出勤、報表、設定與維運
│  ├─ attendance_api/     # 打卡裝置 API
│  ├─ auth/               # 登入、登出與密碼流程
│  ├─ duty/               # 值班／保全工作日誌
│  ├─ services/           # 排班、通知、備份、文件、薪資等業務服務
│  ├─ student/            # 工讀生功能
│  ├─ templates/          # Jinja2 中英雙語介面
│  └─ static/             # CSS、JavaScript 與本機 vendor assets
├─ attendance-terminal/   # Windows 打卡終端與建置／更新腳本
├─ deployment/            # XAMPP、Waitress、備份、復原與更新工具
├─ migrations/            # Alembic database migrations
├─ portable-windows-launcher/
│                         # 圖形化安裝、啟動、維護與 watchdog
├─ tests/                 # pytest 測試套件
├─ main.html              # 原始排班 prototype，保留作 UX 與規則參考
├─ config.py              # 環境設定
├─ requirements*.txt      # 正式／開發相依套件
└─ wsgi.py                # WSGI entry point
```

業務邏輯集中於 `app/services/`，route 主要負責 HTTP 輸入、權限與回應；新增資料結構須透過 Alembic migration，避免以啟動時臨時改表的方式維護 schema。

## 主要更新沿革

[完整提交紀錄](https://github.com/MiniDora1122/yzudorm-staff-system/commits/main/)

| 日期 | 版本節點 | 主要內容 |
| --- | --- | --- |
| 2026-12-30 | [`a4a678b`](https://github.com/MiniDora1122/yzudorm-staff-system/commit/a4a678b) | 新增離線授權、站台啟用與到期後的管理功能 |
| 2026-12-30 | [`87018e7`](https://github.com/MiniDora1122/yzudorm-staff-system/commit/87018e7) | 管理員可調整或停用每日工時上限，保留既有排班 |
| 2026-12-08 | [`03e8bf9`](https://github.com/MiniDora1122/yzudorm-staff-system/commit/03e8bf9) | 支援切換備份目錄，歷史備份保留原位 |
| 2026-12-07 | [`f3c3c94`](https://github.com/MiniDora1122/yzudorm-staff-system/commit/f3c3c94) | 新增工讀生與值班／保全工作日誌、出勤補正、Outlook 日報。改善終端帳密處理、離線佇列、報表輸出、通知與隔離復原演練 |
| 2026-12-06 | [`64a1ca1`](https://github.com/MiniDora1122/yzudorm-staff-system/commit/64a1ca1) | 加強 Git 更新期間的正式資料保護 |

<details>
<summary>展開 2026 年 8 月的更新紀錄</summary>

| 日期 | 版本節點 | 主要內容 |
| --- | --- | --- |
| 2026-08-24 | [`49976e3`](https://github.com/MiniDora1122/yzudorm-staff-system/commit/49976e3) | 更新改為線上驗證，取消手動輸入 trusted commit |
| 2026-08-24 | [`58a2624`](https://github.com/MiniDora1122/yzudorm-staff-system/commit/58a2624) | Session 固定攻擊防護、登入限流、安全回應標頭、時區篩選修正、通知同步分流、SQLite 寫入協調、一致性備份與文件可解密驗證、復原演練、有效日最低工資、可排班時段、出勤核對與計薪時數、月份結束檢查清單 |
| 2026-08-23 | [`3e5b41b`](https://github.com/MiniDora1122/yzudorm-staff-system/commit/3e5b41b) | 修正自動備份；新增一次性限時打卡註冊包、裝置網路介面識別與打卡流程調整 |
| 2026-08-20 | [`99f45f4`](https://github.com/MiniDora1122/yzudorm-staff-system/commit/99f45f4) | 修正代理來源 IP 判定並加入上下班打卡功能 |
| 2026-08-18 | [`5fd039b`](https://github.com/MiniDora1122/yzudorm-staff-system/commit/5fd039b) | 改善管理員與學生班表顯示、日期資訊及已發布班表瀏覽 |
| 2026-08-17 | [`c83272f`](https://github.com/MiniDora1122/yzudorm-staff-system/commit/c83272f) | 將請假與換班申請者原因設為必填 |
| 2026-08-14 | [`77f13a5`](https://github.com/MiniDora1122/yzudorm-staff-system/commit/77f13a5) | 改善每週重複排班連續新增體驗並修正稽核時間顯示 |
| 2026-08-13 | [`2b28771`](https://github.com/MiniDora1122/yzudorm-staff-system/commit/2b28771) | 修正已刪除地點仍殘留月曆及無法重新建立的問題 |
| 2026-08-13 | [`8ff41f7`](https://github.com/MiniDora1122/yzudorm-staff-system/commit/8ff41f7) | 修正既有功能與介面問題 |
| 2026-08-13 | [`eaf7db1`](https://github.com/MiniDora1122/yzudorm-staff-system/commit/eaf7db1) | 調整薪資即時計算及外籍生必要文件上傳後的系統使用規則 |
| 2026-08-13 | [`112f945`](https://github.com/MiniDora1122/yzudorm-staff-system/commit/112f945) | 修正功能整合後的已知問題 |
| 2026-08-13 | [`3762fa4`](https://github.com/MiniDora1122/yzudorm-staff-system/commit/3762fa4) | 新增草稿／發布排班、帳號封存復原、自動備份、學生群組、缺員需求、月份排班鎖定及 Git 更新保護 |
| 2026-08-13 | [`9b3efba`](https://github.com/MiniDora1122/yzudorm-staff-system/commit/9b3efba) | 改善 Windows Launcher 安裝、啟動與更新操作 |
| 2026-08-13 | [`0853d06`](https://github.com/MiniDora1122/yzudorm-staff-system/commit/0853d06) | 新增名冊欄位排序、可設定每週時數限制與 Launcher 自動啟動 |
| 2026-08-12 | [`5c74b09`](https://github.com/MiniDora1122/yzudorm-staff-system/commit/5c74b09) | 新增系統搬移工具並修復既有問題 |
| 2026-08-12 | [`8f477d2`](https://github.com/MiniDora1122/yzudorm-staff-system/commit/8f477d2) | 新增管理員安全事件與操作稽核查詢 |
| 2026-08-12 | [`65543ef`](https://github.com/MiniDora1122/yzudorm-staff-system/commit/65543ef) | 補充系統總覽、功能及部署說明 |
| 2026-08-11 | [`032da95`](https://github.com/MiniDora1122/yzudorm-staff-system/commit/032da95) | 新增未完成／已完成通知中心、證件管理員審核與每日時數矩陣報表 |
| 2026-08-11 | [`9afa640`](https://github.com/MiniDora1122/yzudorm-staff-system/commit/9afa640) | 建立可部署的 Flask／SQLAlchemy 基礎系統與核心排班、工作流程、文件及報表功能 |

</details>

### 版本管理原則

- README 記錄目前能力與重要里程碑；逐筆程式差異以 Git commit 為準。
- Database schema 變更必須附 migration。
- 功能提交前應執行測試，commit message 應說明「改了什麼」及必要的相容性注意事項。
- 正式資料、機密、備份、輸出報表與執行檔建置暫存不得進入版本控制。
- 建議後續發布穩定版本時建立 Git tag／GitHub Release，並將面向部署者的破壞性變更整理於 release notes。

## 文件索引

| 文件 | 適用情境 |
| --- | --- |
| [離線授權指南](deployment/LICENSING.md) | 站台啟用、續期、到期與移機 |
| [AGENTS.md](AGENTS.md) | 專案規則、角色權限、資料安全與開發原則 |
| [CODEX_TASK.md](CODEX_TASK.md) | 原始分階段功能規格與驗收方向 |
| [Launcher 首次使用](portable-windows-launcher/FIRST_USE.md) | Windows 圖形化安裝、首次管理員與基本操作 |
| [Windows／XAMPP 正式部署](deployment/DEPLOYMENT_WINDOWS_XAMPP.md) | Waitress、Apache、排程、備份及搬移 |
| [XAMPP 安全與代理設定](portable-windows-launcher/XAMPP_GUIDE.md) | HTTPS／HTTP 邊界、X-Forwarded-For、來源 IP 與網路配置 |
| [Private Git 更新指南](deployment/GIT_UPDATE_GUIDE.md) | clone、pull、更新前備份、migration、測試與失敗復原 |
| [打卡終端](attendance-terminal/README.md) | 終端安裝、註冊、離線佇列、加密模式與故障排除 |
| [第三方來源與授權](portable-windows-launcher/THIRD_PARTY_SOURCES.md) | Launcher 使用的第三方元件來源與授權資訊 |

## 授權與使用責任

本 repository 目前未提供獨立的開源授權檔案。除非專案擁有者另行書面授權，不應假設可自由重製、散布或商業使用。

薪資、勞健保、工時及外籍生工作規則屬管理輔助與試算功能。正式使用前，校方仍須依最新法規、主管機關資料、校內人事規章與個資保存政策完成覆核；系統輸出不能取代正式薪資單、投保申報或法律意見。

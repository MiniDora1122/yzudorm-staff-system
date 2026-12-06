# Git 長期更新教學

Git 保存程式、migration、空白設定範例及隨程式發布的 Launcher／打卡終端。正式資料與憑證留在主機或受保護的備份。

| 禁止提交的資料 | 目前存放位置或格式 |
| --- | --- |
| Flask、資料庫、證件與 Outlook 的正式設定 | `.env`、`application-env.backup`；包含 `SECRET_KEY`、`DATABASE_URL`、`DOCUMENT_ENCRYPTION_KEY`、`WORK_LOG_MAIL_CLIENT_SECRET`、寄件人清單與組織設定 |
| 帳號、工讀生個資、班表、出勤、工作日誌、寄送紀錄、稽核與 Outlook OAuth 授權 | `instance/dorm_staff.db`、SQLite 附屬檔、資料庫匯出；OAuth 密文同樣屬於敏感資料 |
| 居留證、工作證與解密金鑰 | `instance/private_documents/`、`instance/private_keys/` 及自訂存放路徑，包含加密的 `.bin` 檔 |
| 打卡終端註冊與離線資料 | `*.dormclock`、`%LOCALAPPDATA%\DormAttendanceTerminal\device.json`、`queue.db`、`installation-id` |
| 備份、報表、郵件與維運資料 | 自動備份與搬家 ZIP、正式 CSV／Excel、郵件匯出、含個資的截圖或附件、Session、日誌、TLS 私鑰與憑證容器、主機專用的 `launcher.ini` |

`.gitignore` 依檔名及路徑判斷。重新命名的資料、證件照片、截圖，以及貼進程式或 README 的密碼、Token 仍需人工檢查。若某個檔案曾被提交，新增忽略規則不會把它移出 Git。請停止發布並先更換外洩的憑證或撤銷授權，再處理追蹤及歷史。

## 已有 origin 的專案

在開發機執行 `git status -sb` 和 `git remote -v` 確認分支及遠端，再到 Git 服務確認該 repository 的可見性符合校方要求。現有專案可直接從「四、舊電腦日常開發與發布」開始。新電腦若已經是同一個 repository 的 clone，可直接從「五、新電腦安全更新」開始。已有正式資料的非 Git 資料夾，請先備份，另建 clone，再使用 Launcher「移轉／還原資料」導入。

## 一、建立 Private remote repository

可使用 GitHub Private repository、學校 GitLab 或其他私有 Git server。若使用 GitHub：

1. 登入 GitHub，建立新的 repository。
2. Visibility 選擇 **Private**。
3. 不要預先加入 README、`.gitignore` 或 License，保持空 repository。
4. 複製 HTTPS 或 SSH remote URL。

以下以 `https://github.com/ACCOUNT/dorm-staff-system.git` 為例，請換成真正網址。

## 二、舊電腦建立第一個版本

```powershell
Set-Location "C:\Users\yangl\Documents\ChatGPT\宿舍工讀生系統"

git config --local user.name "你的姓名"
git config --local user.email "你的工作 Email"
git branch -M main
```

加入檔案前先確認敏感資料會被忽略：

```powershell
git check-ignore .env
git check-ignore instance\dorm_staff.db
git check-ignore instance\private_keys\document-fernet.key
git check-ignore outputs\portable-backups\example.zip
```

每個指令都應回傳對應路徑。接著：

```powershell
git add .
git status
```

在 staged files 中不可看到 `.env`、`instance`、`.db`、證件、金鑰、報表或 ZIP。再做一次機器檢查：

```powershell
git diff --cached --name-only | Select-String -Pattern '(^|/)(\.env|instance|outputs|tmp)(/|$)|\.db$|\.zip$'
```

正常應沒有輸出。確認後建立並上傳第一個版本：

```powershell
git commit -m "Initial production-ready dorm staff system"
git remote add origin https://github.com/ACCOUNT/dorm-staff-system.git
git push -u origin main
```

GitHub HTTPS 不接受帳號密碼登入 Git；依 GitHub 畫面使用瀏覽器授權、Personal Access Token，或改用 SSH key。

## 三、第一次搬到新電腦

舊電腦先停止系統並建立 portable backup：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass `
  -File ".\deployment\create-portable-backup.ps1" `
  -Destination "E:\dorm-staff-migration.zip"
```

新電腦不要把 portable ZIP 直接當作日後 Git repository。先 clone 程式：

```powershell
git clone https://github.com/ACCOUNT/dorm-staff-system.git D:\DormStaffSystem
New-Item -ItemType Directory -Path D:\DormStaffMigration
Expand-Archive -LiteralPath E:\dorm-staff-migration.zip -DestinationPath D:\DormStaffMigration
```

只把正式環境與資料複製到 clone：

```powershell
Copy-Item -LiteralPath D:\DormStaffMigration\.env -Destination D:\DormStaffSystem\.env
Copy-Item -LiteralPath D:\DormStaffMigration\instance -Destination D:\DormStaffSystem\instance -Recurse
```

若以 XAMPP Apache 提供校方核准的內網 HTTP，確認 `.env` 的設定。Outlook OAuth 回呼及打卡傳輸另依其功能設定與部署規範處理：

```dotenv
FLASK_DEBUG=0
SESSION_COOKIE_SECURE=0
TRUST_PROXY=1
PROXY_FIX_X_FOR=1
PROXY_FIX_X_PROTO=1
PROXY_FIX_X_HOST=1
```

安裝與啟動：

```powershell
Set-Location D:\DormStaffSystem
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\deployment\install-production.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\deployment\register-startup-task.ps1
```

確認登入、排班、報表與至少一份既有證件後，安全刪除 `D:\DormStaffMigration`；該目錄包含完整個資與金鑰。

## 四、舊電腦日常開發與發布

每次完成新功能：

```powershell
Set-Location "C:\Users\yangl\Documents\ChatGPT\宿舍工讀生系統"
git status
.\.venv\Scripts\python.exe -m pytest -q
git add -- <本次要發布的檔案路徑>
git ls-files -ci --exclude-standard
git diff --cached --name-status
git diff --cached
git commit -m "說明這次更新內容"
git push origin main
```

請將 `<本次要發布的檔案路徑>` 換成實際路徑。`git ls-files -ci --exclude-standard` 應無輸出。逐項讀過暫存清單和差異，再執行 commit 與 push。禁止強制加入忽略中的檔案。

## 五、新電腦安全更新

如果正式機由 Windows Launcher 管理，開啟 `portable-windows-launcher/DormStaffLauncher.exe`，按「Git 安全更新」，依畫面完成更新。它會備份、檢查並套用版本。詳細的失敗復原方式見 [Launcher 首次使用說明](../portable-windows-launcher/FIRST_USE.md#git-更新)。

如果正式機由 `DormStaffSystem-Waitress` 工作排程管理，請以系統管理員 PowerShell 執行，並把備份直接放到加密外接磁碟。手動啟動的 Waitress 請先關閉，再執行腳本。

```powershell
Set-Location D:\DormStaffSystem
powershell.exe -NoProfile -ExecutionPolicy Bypass `
  -File .\deployment\update-from-git.ps1 `
  -Remote origin `
  -Branch main `
  -BackupDirectory E:\DormStaffBackups
```

腳本會依序：

1. 拒絕更新有未提交修改的正式 working tree。
2. 停止 `DormStaffSystem-Waitress`。
3. 建立包含 SQLite、證件及金鑰的更新前備份。
4. 執行 `git fetch` 與 `git merge --ff-only`。
5. 更新 Python dependencies。
6. 執行 `flask db upgrade`，保留既有資料並套用 migration。
7. 驗證 application 能載入。
8. 重新啟動 Waitress 排程。

腳本不會執行 `seed`，也不會從 Git 覆蓋 `.env` 或 `instance`。

## 六、更新後驗證

每次至少確認：

1. 管理員與學生可以登入、登出。
2. 原有學生、排班、請假及換班仍存在。
3. 報表可下載。
4. 既有證件可預覽、下載。
5. 新功能可操作。
6. `instance/logs` 與 Apache error log 沒有錯誤。

## 七、更新失敗復原

更新腳本會印出舊 commit hash 及備份 ZIP。若 migration 已執行，不可只把 Git 切回舊版，資料庫也必須一起恢復。

先停止服務並解壓備份到暫存目錄：

```powershell
Stop-ScheduledTask -TaskName DormStaffSystem-Waitress
New-Item -ItemType Directory -Path D:\DormStaffRollback
Expand-Archive -LiteralPath E:\DormStaffBackups\before-git-update-時間.zip -DestinationPath D:\DormStaffRollback
```

將目前 instance 改名保留，再恢復備份資料：

```powershell
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
Rename-Item D:\DormStaffSystem\instance "instance-failed-$stamp"
Copy-Item D:\DormStaffRollback\instance D:\DormStaffSystem\instance -Recurse
Copy-Item D:\DormStaffRollback\.env D:\DormStaffSystem\.env -Force
```

把程式切回更新腳本顯示的舊 commit：

```powershell
Set-Location D:\DormStaffSystem
git reset --hard 舊COMMIT_HASH
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -c "from app import create_app; app=create_app(); print('Rollback import OK')"
Start-ScheduledTask -TaskName DormStaffSystem-Waitress
```

驗證成功後再移除 rollback 暫存資料。不要對已恢復的舊資料庫執行較新版本的 migration。


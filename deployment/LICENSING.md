# 宿舍工讀生系統｜離線授權

新版本啟用後，公鑰或有效授權缺失時會立即進入受限模式。升級前請先在測試站完成下列流程，安排好正式切換時間與打卡替代流程。不要將測試站的狀態複製到另一個獨立站台。

## 雙擊使用授權精靈

開啟 `developer-tools\LicenseWizard.exe`，不需安裝 Python 或輸入指令。已經設定過密碼的人請在原 Windows 帳號下直接解鎖。新使用者依畫面設定密碼後，請另外備份整個 `%USERPROFILE%\DormLicenseManager`，切勿交付私鑰、歷史資料或開發者工具。

### 免綁定授權（預設）

1. 解鎖後直接填到期日，例如 2027-07-31。單位名稱和公開聯絡資訊可留空。免綁定授權必須有期限。
2. 按「產生免綁定授權檔」，確認期限後開啟輸出資料夾。檔案存放在 `%USERPROFILE%\DormLicenseManager\portable`。
3. 使用新版網站並配置相同開發者公鑰的站台，皆可由管理員在「設定 → 系統授權」匯入這份 .lic，無須提供安裝識別碼。首次部署可按「匯出公鑰」放入交付版 app 目錄。請勿交付私鑰。
4. 所有副本的期限都以臺灣時間計算，範例授權在 2027-08-01 00:00 到期。單位名稱只供顯示，無法阻止轉傳。若要限制特定站台，請改用單站授權。
5. 續期可從簽發紀錄選取原授權，填寫新日期後重新簽發。請保留同一份簽發歷史，免綁定授權會使用高於所有既有簽發版本的新序號。各站只能匯入較新版本。簽發新檔不會遠端改變已發出的舊檔，縮短期限也須由站台匯入才生效。

### 單站授權（本機）

1. 按「單站・本機」，選取包含 app 資料夾與 wsgi.py 的系統根目錄。確認路徑後精靈會讀取安裝識別碼，缺少識別碼或公鑰時會建立。若公鑰不同會停止。
2. 填入單位名稱（例如「YZU-001 元智大學宿舍服務組」）、到期日或永久授權。可在「新增聯絡資訊」輸入公開的姓名、信箱、電話或 LINE，上限 300 字。留空則不顯示。更新時會帶入原資料，清空後重新簽發即可移除。
3. 按「確認資料並套用至本機站台」。核對視窗中的站台、期限與聯絡資訊，確認才會簽發並套用。這項操作會立即影響所選站台，請勿誤選正式站。完成後精靈會重新上鎖。
4. 到管理員「設定 → 系統授權」重新整理確認。舊版網站須先更新後端與模板才會顯示新欄位。聯絡資訊在授權頁顯示，授權到期後也會出現在公開登入頁與受限提示。請只填願意對外公開的資訊。

### 單站授權（遠端）

按「單站・遠端」，貼上目標站台的安裝識別碼，或從「簽發紀錄」選取舊資料。識別碼必須來自目標站台。確認簽發後開啟輸出資料夾，只交付該站的 .lic 檔。第一次部署時可按「匯出公鑰」將 license_public.txt 放到交付版 app 目錄。管理員在「系統授權」匯入 .lic 才會生效。只想取回之前的檔案可選取紀錄後按「重新輸出」。

維護者可在已安裝 PyInstaller 的開發環境使用 `scripts\build-license-wizard.ps1` 重建精靈。以下指令僅供保留的命令列工具使用，不必重複初始化。

## 命令列工具首次設定

在開發者自己的 Windows 帳號，以專案根目錄為工作目錄。

```powershell
.\developer-tools\LicenseManager.exe init
Copy-Item -LiteralPath "$HOME\DormLicenseManager\license_public.txt" -Destination ".\app\license_public.txt"
```

第一次需自行輸入兩次至少 12 字元的密碼，不會顯示輸入內容。若已有簽發紀錄，請使用原金鑰及原歷史資料，勿重新初始化。僅複製公鑰到交付版 app 目錄，若已有公鑰，先比對是否為同一把。

- 私下備份整個 `%USERPROFILE%\DormLicenseManager`，包含加密私鑰、history.db 和各站授權檔。每次簽發或改密碼後更新備份。密碼請另行妥善保存。
- 交付時排除開發者目錄、developer-tools、scripts/license_manager.py 以及建置暫存。公鑰已排除 Git，使用全新 checkout 部署時請另行放置並限制寫入權限。
- 未打包時可用 `.\.venv\Scripts\python.exe scripts\license_manager.py init` 等同名指令。重建 EXE 需在開發者環境安裝 PyInstaller，執行下列命令。

```powershell
.\.venv\Scripts\python.exe -m PyInstaller --onefile --name LicenseManager --distpath developer-tools --workpath tmp/lic-build --specpath tmp scripts/license_manager.py
```

## 命令列單站開通與續期

安裝識別碼由目標站台首次檢查授權時自動產生，格式為 8-4-4-4-12 碼的 UUID。請勿自行編號或複製其他站台的識別碼。若要標示單位代號，可在「單位名稱」輸入「YZU-001 元智大學宿舍服務組」。格式輸錯可直接重填，按 Enter 可取消。

1. 在站台啟動系統，從 Launcher 的「系統授權」或管理員「設定 → 系統授權」進入。使用 HTTPS 反向代理時請開啟正式網址的 /admin/license。管理員登入後複製安裝識別碼。
2. 在開發者電腦執行下列對應命令。輸入密碼、識別碼、首次建立的單位名稱及到期日，檢查摘要後輸入 y。
3. 只將該站新簽發的 .lic 交給管理員。在授權頁選取檔案，按「匯入授權檔」並確認，核對單位、版本和期限。無須重啟。若匯入失敗，舊授權仍保留。
4. 續期或縮短期限都用 renew，期限最早可設為今天。每次簽發版本遞增，只有新版本可匯入。工具顯示的是簽發紀錄，應以站台顯示為準。

```powershell
.\developer-tools\LicenseManager.exe create
.\developer-tools\LicenseManager.exe renew
.\developer-tools\LicenseManager.exe permanent
.\developer-tools\LicenseManager.exe status
.\developer-tools\LicenseManager.exe history
.\developer-tools\LicenseManager.exe password
```

## 到期及維護

- 以臺灣日曆日為準，截止日整天有效。30 天內在儀表板提示，14 天內在管理頁提示，7 天內改紅色，最後一天顯示今天到期。
- 已到期時一般服務暫停。可由管理員登入，匯出月時數與每日時數、備份及匯入授權。保留健康檢查及備份演練，暫停例行寄信和清理。既有終端離線時仍可能暫存刷卡，伺服器在到期後只接受通過裝置認證、落在授權期間且符合原有 30 天檢查的離線刷卡補傳。請於截止前同步終端。
- 本機狀態在 instance/license/state.sqlite3，含安裝識別碼、最後日期、最高版本、簽章內容及匯入紀錄。請於停機時另行備份該目錄及 app/license_public.txt，既有業務備份不包含完整授權狀態。原站移機須停用舊站後保留該狀態，或用新識別碼重新簽發。
- 日期早於最後記錄日會被拒絕。先校正伺服器時間，若曾誤設未來日期請由開發者核對並安排新站重簽。離線授權不能遠端撤銷，也無法阻止有主機管理權限者替換程式、公鑰、還原整份舊狀態或複製整台機器。

"""Double-click developer tool. Only the public key and signed licenses leave this machine."""
import os
import sqlite3
import sys
import tkinter as tk
from datetime import date, datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from uuid import UUID

if __package__:
    from scripts import license_manager as manager
    from app.services.license_store import site_license, verify
else:
    import license_manager as manager
    if not getattr(sys, "frozen", False):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "services"))
    from license_store import site_license, verify

BASE = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parents[1]
NAVY = "#123454"
BLUE = "#1466b1"
BG = "#f1f5fa"


def unlock(secret, confirm=None):
    home = manager.HOME
    path = home / "private_key.pem"
    public = home / "license_public.txt"
    if confirm is not None:
        if len(secret) < 12 or secret != confirm:
            raise ValueError("密碼至少 12 字，兩次輸入必須相同。 / Use at least 12 characters. Both passwords must match.")
        home.mkdir(exist_ok=True)
        if path.exists() or public.exists() or (home / "history.db").exists():
            raise ValueError("偵測到既有金鑰或紀錄，請先還原原始私鑰，不可重新初始化。 / Existing records found. Restore the original private key before continuing.")
        key = manager.Ed25519PrivateKey.generate()
        data = key.private_bytes(manager.ser.Encoding.PEM, manager.ser.PrivateFormat.PKCS8,
                                 manager.ser.BestAvailableEncryption(secret.encode()))
        with path.open("xb") as stream:
            stream.write(data)
    else:
        try:
            key = manager.ser.load_pem_private_key(path.read_bytes(), secret.encode())
        except (ValueError, TypeError):
            raise ValueError("無法解鎖私鑰，請確認開發者密碼及金鑰檔。 / Cannot unlock the private key. Check the developer password and key file.") from None
    ensure_public(public, key)
    return key


def ensure_public(path, key):
    expected = key.public_key().public_bytes_raw().hex()
    if path.exists():
        if path.read_text("ascii").strip().lower() != expected:
            raise ValueError("公鑰與目前私鑰不符。已停止，未覆寫既有公鑰。 / Key mismatch. The existing public key was not overwritten.")
    else:
        with path.open("x", encoding="ascii") as stream:
            stream.write(expected)


def local_site(folder, key, token=None):
    if not (folder / "app/services/licensing.py").is_file() or not (folder / "wsgi.py").is_file():
        raise ValueError("請選擇含 app 資料夾與 wsgi.py 的宿舍工讀生系統根目錄。 / Select the system folder containing app and wsgi.py.")
    public = folder / "app/license_public.txt"
    ensure_public(public, key)
    result = site_license(folder / "instance/license", public, token)
    if not result.installation or (not result.active and result.status not in ("尚未授權", "已到期")):
        raise ValueError(result.status_label)
    return result


def fields(uid, org, end, permanent, contact, *, portable=False):
    if portable:
        uid = manager.PORTABLE
        org = org.strip() or "宿舍工讀生系統"
        permanent = False
    else:
        try:
            uid = str(UUID(uid.strip()))
        except ValueError:
            raise ValueError("請貼上站台「系統授權」頁的完整 UUID。YZU-001 等代號請填在單位名稱。 / Paste the UUID from System license. Put codes like YZU-001 in the organization name.") from None
    if not 1 <= len(org.strip()) <= 100:
        raise ValueError("單位名稱須為 1 至 100 字。 / Enter an organization name of 1–100 characters.")
    if len(contact.strip()) > 300:
        raise ValueError("聯絡資訊最多 300 字。 / Limit contact details to 300 characters.")
    expiry = None
    if not permanent:
        try:
            expiry = date.fromisoformat(end.strip())
        except ValueError:
            raise ValueError("請填寫有效的到期日，格式為 YYYY-MM-DD。 / Enter a valid expiry date in YYYY-MM-DD format.") from None
        if expiry < datetime.now(manager.TW).date():
            raise ValueError("到期日不可早於今天。 / The expiry date cannot be earlier than today.")
        expiry = expiry.isoformat()
    return uid, org.strip(), expiry, contact.strip()


class Wizard:
    def __init__(self, window):
        self.root = window
        window.title("宿舍工讀生系統  ｜  開發者授權精靈 / License Wizard")
        window.configure(bg=BG)
        window.option_add("*Font", ("Microsoft JhengHei UI", 10))
        style = ttk.Style(window)
        style.theme_use("clam")
        style.configure(".", font=("Microsoft JhengHei UI", 10), background=BG, foreground=NAVY)
        style.configure("TButton", background="#e0ebf6", padding=(12, 6), borderwidth=0)
        style.map("TButton", background=[("active", "#cce1f5")])
        style.configure("Primary.TButton", background=BLUE, foreground="white", padding=(18, 8))
        style.map("Primary.TButton", background=[("active", "#104a84")])
        style.configure("TEntry", padding=5, fieldbackground="white")
        self.db = None
        window.report_callback_exception = self.error
        self.lock()

    def error(self, kind, err, trace):
        if isinstance(err, sqlite3.IntegrityError):
            msg = "已有相同版本，請重新載入站台後再試。 / This revision already exists. Reload the site and try again."
        elif isinstance(err, (ValueError, OSError, sqlite3.Error)):
            msg = str(err)
        else:
            msg = "操作失敗，請確認檔案權限和安裝目錄。 / Check the file permissions and installation folder."
        messagebox.showerror("未完成 / Unable to complete", msg, parent=self.root)

    def confirm(self, title, message, action):
        dialog = tk.Toplevel(self.root, bg=BG, padx=20, pady=16)
        dialog.title(title)
        dialog.transient(self.root)
        answer = tk.BooleanVar(value=False)
        ttk.Label(dialog, text=message, wraplength=540, justify="left").pack(anchor="w")
        buttons = ttk.Frame(dialog)
        buttons.pack(fill="x", pady=(15, 0))

        def accept():
            answer.set(True)
            dialog.destroy()

        ttk.Button(buttons, text=action, style="Primary.TButton", command=accept).pack(side="right")
        cancel = ttk.Button(buttons, text="取消 / Cancel", command=dialog.destroy)
        cancel.pack(side="right", padx=8)
        dialog.bind("<Escape>", lambda event: dialog.destroy())
        dialog.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - dialog.winfo_reqwidth()) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - dialog.winfo_reqheight()) // 2
        dialog.geometry(f"+{max(0, x)}+{max(0, y)}")
        dialog.grab_set()
        cancel.focus_set()
        self.root.wait_window(dialog)
        return answer.get()

    def page(self, title, subtitle):
        self.root.unbind("<Return>")
        for widget in self.root.winfo_children():
            widget.destroy()
        bar = tk.Frame(self.root, bg=NAVY, padx=24, pady=13)
        bar.pack(fill="x")
        tk.Label(bar, text=title, bg=NAVY, fg="white", font=("Microsoft JhengHei UI", 16, "bold")).pack(anchor="w")
        tk.Label(bar, text=subtitle, bg=NAVY, fg="#c7dff4", justify="left").pack(anchor="w")
        self.body = ttk.Frame(self.root, padding=(24, 14))
        self.body.pack(fill="both", expand=True)
        self.body.columnconfigure(1, weight=1)

    def resize(self, width):
        self.root.update_idletasks()
        w = max(width, self.root.winfo_reqwidth())
        h = self.root.winfo_reqheight()
        self.root.geometry(f"{w}x{h}+{max(0,(self.root.winfo_screenwidth()-w)//2)}+{max(0,(self.root.winfo_screenheight()-h)//2-20)}")
        self.root.minsize(w, h)

    def entry(self, row, text, **kwargs):
        ttk.Label(self.body, text=text).grid(row=row, column=0, sticky="w", padx=(0,14))
        box = ttk.Entry(self.body, **kwargs)
        box.grid(row=row, column=1, sticky="ew", pady=5)
        return box

    def lock(self):
        if self.db:
            self.db.close()
        self.db = self.key = None
        first = not (manager.HOME / "private_key.pem").exists()
        self.page("開發者授權精靈 / License Wizard", "首次使用，請設定至少 12 字的開發者密碼。\nCreate a developer password of at least 12 characters." if first else "使用原有的開發者密碼解鎖，無須重新初始化。\nEnter your existing developer password to unlock the wizard.")
        pwd = self.entry(0, "設定密碼 / New password" if first else "開發者密碼 / Developer password", show="●")
        again = self.entry(1, "確認密碼 / Confirm password", show="●") if first else None

        def submit(event=None):
            self.key = unlock(pwd.get(), again.get() if first else None)
            pwd.delete(0, "end")
            self.db = manager.history_db()
            if first:
                messagebox.showinfo("初始化完成 / Setup complete", f"請私下備份整個資料夾，切勿交付私鑰。\nBack up this folder. Never share the private key.\n{manager.HOME}")
            self.form()

        ttk.Button(self.body, text="建立金鑰 / Create keys" if first else "解鎖授權工具 / Unlock", style="Primary.TButton",
                   command=submit).grid(row=2, columnspan=2, sticky="ew", pady=10)
        self.root.bind("<Return>", submit)
        pwd.focus_set()
        self.resize(560)

    def form(self):
        self.page("建立與更新授權 / Issue or renew a license", "免綁定授權只需填寫到期日。選擇單站授權可限制使用的站台。\nPortable licenses only require an expiry date. Choose single-site to restrict use to one site.")
        self.folder = None
        self.rows = self.db.execute("SELECT id,org,rev,expiry,token FROM history ORDER BY issued DESC").fetchall()
        top = ttk.Frame(self.body)
        top.grid(row=0, columnspan=2, sticky="ew", pady=(0, 10))
        for text, command in [("免綁定授權\nPortable", self.form), ("單站・本機\nLocal site", self.local), ("單站・遠端\nRemote site", self.remote),
                              ("匯出公鑰\nExport public key", self.show_public), ("鎖定\nLock", self.lock)]:
            ttk.Button(top, text=text, command=command).pack(side="left", padx=(0,7))
        ttk.Label(self.body, text="簽發紀錄 / History").grid(row=1, column=0, sticky="w")
        history = ttk.Frame(self.body)
        history.grid(row=1, column=1, sticky="ew")
        self.history = ttk.Combobox(history, state="readonly", width=46, values=[
            f"{org} ｜ 第 {rev} 版 / Rev. {rev} ｜ {end or '永久 / Perpetual'} ｜ {'免綁定 / Portable' if uid == manager.PORTABLE else uid[:8]}" for uid,org,rev,end,_ in self.rows])
        self.history.pack(side="left", fill="x", expand=True)
        self.history.set("選取紀錄可帶入續期資料 / Select a record to renew" if self.rows else "尚無簽發紀錄 / No licenses issued")
        self.history.bind("<<ComboboxSelected>>", self.load_history)
        ttk.Button(history, text="重新輸出 / Export again", command=self.reexport).pack(side="right", padx=(8,0))
        self.uid = self.entry(2, "安裝識別碼 / Installation ID")
        self.uid_label = self.body.grid_slaves(row=2, column=0)[0]
        self.org = self.entry(3, "單位名稱 / Organization")
        self.org_label = self.body.grid_slaves(row=3, column=0)[0]
        self.end = self.entry(4, "到期日 / Expiry date")
        self.permanent = tk.BooleanVar()
        dates = ttk.Frame(self.body)
        dates.grid(row=5, column=1, sticky="ew")
        ttk.Label(dates, text="YYYY-MM-DD，含當日（臺灣時間） / Inclusive (Taiwan time)").pack(side="left")
        self.permanent_box = ttk.Checkbutton(dates, text="永久授權 / Perpetual", variable=self.permanent,
                                             command=self.toggle)
        ttk.Label(self.body, text="新增聯絡資訊（選填）\nContact (optional)").grid(row=6, column=0, sticky="w")
        self.contact = tk.Text(self.body, height=3, width=43, wrap="word", relief="solid",
                               borderwidth=1, padx=6, pady=5, undo=True)
        self.contact.grid(row=6, column=1, sticky="ew", pady=(12,4))
        ttk.Label(self.body, text="姓名、信箱、電話或 LINE，限 300 字。到期後未登入者也看得到。\nName, email, phone or LINE (300 characters max).\nVisible without sign-in after expiry. Use public details only.",
                  foreground="#785113").grid(row=7, column=1, sticky="w")
        self.status = ttk.Label(self.body, wraplength=600)
        self.status.grid(row=8, columnspan=2, sticky="w", pady=(14,8))
        self.submit = ttk.Button(self.body, text="確認資料並產生授權檔 / Review and issue", style="Primary.TButton", command=self.issue)
        self.submit.grid(row=9, columnspan=2, sticky="ew")
        self.set_mode(True)
        self.end.focus_set()

    def set_mode(self, portable):
        self.portable = portable
        self.permanent.set(False)
        self.toggle()
        self.org_label.configure(text="單位名稱（選填）\nOrganization (optional)" if portable else "單位名稱 / Organization")
        for widget in (self.uid, self.uid_label):
            if portable:
                widget.grid_remove()
            else:
                widget.grid()
        if portable:
            self.permanent_box.pack_forget()
            self.status.configure(text="免綁定  ·  使用相同公鑰的站台都可匯入這份授權，期限相同。\nPortable · All sites with the same public key share this expiry date.")
            self.submit.configure(text="產生免綁定授權檔 / Issue portable license")
        else:
            self.permanent_box.pack(side="right")
            self.status.configure(text="單站授權  ·  從管理員「系統授權」頁複製識別碼。\nSingle-site · Copy the installation ID from Admin → System license.")
            self.submit.configure(text="確認資料並產生單站授權檔 / Issue single-site license")
        self.resize(800)

    def remote(self):
        self.form()
        self.set_mode(False)
        self.uid.focus_set()

    def toggle(self):
        self.end.configure(state="disabled" if self.permanent.get() else "normal")

    def show_public(self):
        folder = filedialog.askdirectory(title="選取公鑰輸出位置，例如交付版本的 app 目錄 / Select the public key destination (app folder)")
        if folder:
            ensure_public(Path(folder) / "license_public.txt", self.key)
            messagebox.showinfo("公鑰已就緒 / Public key ready", str(Path(folder) / "license_public.txt"))

    def fill(self, uid, org, end, contact):
        self.permanent.set(False)
        self.toggle()
        for box, value in [(self.uid, uid), (self.org, org), (self.end, end or "")]:
            box.configure(state="normal")
            box.delete(0, "end")
            box.insert(0, value)
        self.contact.delete("1.0", "end")
        self.contact.insert("1.0", contact)
        self.uid.configure(state="readonly")
        self.org.focus_set()

    def local(self):
        folder = filedialog.askdirectory(title="選擇宿舍工讀生系統根目錄（含 app 和 wsgi.py） / Select the system folder", initialdir=BASE)
        if not folder:
            return
        folder = Path(folder)
        if not self.confirm("連結本機站台 / Connect local site", f"{folder}\n\n讀取識別碼，若缺少公鑰或識別碼將自動建立。既有公鑰不會被覆寫。\nRead the installation ID and create any missing ID or public key. Existing keys are preserved.", "連結 / Connect"):
            return
        site = local_site(folder, self.key)
        self.set_mode(False)
        self.folder = folder
        self.history.set("本機站台 / Local site")
        self.fill(site.installation, site.organization, site.end, site.contact)
        self.status.configure(text=f"本機 / Local site  ·  {site.status_label}  ·  第 {site.revision} 版 / Rev. {site.revision}\n{folder}")
        self.submit.configure(text="確認資料並套用至本機站台 / Review and apply to local site")
        self.resize(800)

    def selected(self):
        index = self.history.current()
        if index < 0:
            raise ValueError("請先選取一筆簽發紀錄。 / Select a license record first.")
        uid, org, rev, end, token = self.rows[index]
        result = verify(token, self.key.public_key(), uid, datetime.now(manager.TW).date())
        if result.revision != rev or not result.start:
            raise ValueError("紀錄簽章無效，請確認金鑰與歷史資料。 / Invalid signature. Check the key and history.")
        return result, token

    def load_history(self, event):
        result, _ = self.selected()
        self.folder = None
        self.set_mode(result.portable)
        self.fill(result.installation, result.organization, result.end, result.contact)

    def reexport(self):
        result, token = self.selected()
        path = manager.export(result.installation, result.revision, token)
        os.startfile(str(path.parent))

    def issue(self):
        uid, org, end, contact = fields(self.uid.get(), self.org.get(), self.end.get(),
                                        self.permanent.get(), self.contact.get("1.0","end-1c"),
                                        portable=self.portable)
        latest = manager.latest_revision(self.db, uid)
        if self.folder:
            site = local_site(self.folder, self.key)
            if uid != site.installation:
                raise ValueError("站台識別碼已變更，請重新選擇站台。 / Installation ID changed. Select the site again.")
            latest = max(latest, site.revision)
        rev = latest + 1
        target = f"立即套用至 / Apply now to {self.folder}" if self.folder else "僅輸出檔案，請交由站台管理員匯入 / Export only. The site administrator must import the file."
        scope = "免綁定，可在多個站台使用 / Portable, valid on multiple sites" if self.portable else uid
        if not self.confirm("確認簽發 / Confirm license", f"{org}　 第 {rev} 版 / Rev. {rev}\n{scope}\n期限 / Valid through: {end or '永久授權 / Perpetual'}\n"
                            f"公開聯絡資訊 / Public contact: {contact or '未提供 / None'}\n\n{target}\n\n確定簽發？ / Issue this license?",
                            "簽發並套用 / Issue and apply" if self.folder else "簽發 / Issue"):
            return
        path, token = manager.record(self.db, self.key, uid, org, rev, end, contact)
        if self.folder:
            try:
                local_site(self.folder, self.key, token)
            except (OSError, ValueError) as exc:
                messagebox.showwarning("已簽發，尚未套用 / Issued but not applied", f"{exc}\n請由管理員匯入 / Ask an administrator to import this file:\n{path}")
                self.lock()
                return
        if self.confirm("已套用至本機 / Applied to local site" if self.folder else "授權檔已產生 / License file created",
                        f"{path}\n\n是否開啟輸出資料夾？ / Open the output folder?", "開啟資料夾 / Open folder"):
            os.startfile(str(path.parent))
        self.lock()


if __name__ == "__main__":
    root = tk.Tk()
    Wizard(root)
    root.mainloop()

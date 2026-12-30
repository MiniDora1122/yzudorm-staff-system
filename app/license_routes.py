from flask import flash, g, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, logout_user

from .decorators import role_required
from .models import Role
from .services.licensing import check_license


def register_license(app):
    @app.before_request
    def enforce_license():
        endpoint = request.endpoint
        if endpoint in {"static", "healthz", "auth.logout"}:
            return
        g.license = check_license()
        if g.license.active or endpoint in {"auth.login", "license_page"}:
            return
        if endpoint == "attendance_api.punch" and g.license.status == "已到期":
            return  # Device verification and offline event date check in punch().
        if current_user.is_authenticated and current_user.role == Role.ADMIN:
            if endpoint in {"auth.change_password", "admin.run_backup_now", "admin.monthly_hours_xlsx",
                            "admin.daily_hours_matrix_xlsx"}:
                return
            if endpoint in {"index", "admin.dashboard"}:
                return redirect(url_for("license_page"))
        elif current_user.is_authenticated:
            logout_user()
        if request.blueprint == "attendance_api" or request.is_json or "/api/" in request.path:
            return jsonify(error=dict(code="LICENSE_REQUIRED", message="系統授權已停用 / System license inactive")), 403
        return render_template("license_blocked.html"), 403

    @app.route("/admin/license", methods=["GET", "POST"])
    @role_required(Role.ADMIN)
    def license_page():
        if request.method == "POST":
            upload = request.files.get("license")
            token = upload.stream.read(16385) if upload else None
            if not token or len(token) > 16384:
                flash("請選擇 16 KB 以內的授權檔。 / Select a license file up to 16 KB.", "danger")
            else:
                result = check_license(token, actor_id=current_user.id)
                if result.active:
                    flash("授權已更新，立即生效。 / The updated license is now active.", "success")
                else:
                    flash("授權未更新 / License not updated — " + result.status_label, "danger")
            return redirect(url_for("license_page"))
        return render_template("license.html", lic=g.license)

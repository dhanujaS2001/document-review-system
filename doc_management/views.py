import os
import re
import zipfile
from io import BytesIO
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.conf import settings
from django.contrib import messages
from django.core.files.base import ContentFile
from django.core.mail import send_mail
from accounts.models import User
from .models import Project, generate_project_code, replace_file
from .report_parser import analyse_report, apply_to_project


def dashboard(request):
    user = User.objects.filter(role="AUTHOR").order_by("-id")
    projects = Project.objects.exclude(status="APPROVED").order_by("-id")

    uploaded_by = request.GET.get("uploaded_by")

    if uploaded_by:
        projects = projects.filter(uploaded_by_id=uploaded_by)
        
    return render(
        request,
        "dashboard.html",
        context={
            "projects": projects,
            "authors": user
        }
    )
    
def upload_project(request):
    if request.method == "POST":
        try:
            uploaded_by = request.POST["uploaded_by"]
            description = request.POST["description"]
            document = request.FILES["project_document"]

            uploaded_user = User.objects.get(id=uploaded_by)
            project_code = generate_project_code(uploaded_user)
            Project.objects.create(
                project_code=project_code,
                description=description,
                project_document=document,
                uploaded_by=uploaded_user
            )
            try:
                send_mail(
                    subject=f"New Project Uploaded: {project_code}",
                    message=(
                        f"A new project has been uploaded.\n\n"
                        f"Project Code: {project_code}\n"
                        f"Uploaded By: {uploaded_user.get_full_name()}\n"
                        f"Description: {description}"
                    ),
                    from_email=None,  # uses DEFAULT_FROM_EMAIL
                    recipient_list=["muhsinsj633@gmail.com","Safestepsafety@gmail.com"],  
                    fail_silently=False,
                )
            except Exception as e:
                print(f"Project uploaded but failed to send email: {e}")
            messages.success(request, f"Project {project_code} uploaded successfully.")

        except User.DoesNotExist:
            messages.error(request, "Selected author does not exist.")
        except Exception as e:
            messages.error(request, f"Something went wrong while uploading: {e}")
    
    return redirect("dashboard")


def review_project(request):

    if request.method == "POST":
        try:
            review_doc = request.FILES.get("review_document")
            project = Project.objects.get(pk=request.POST["project_id"])
            project.reviewed_by = User.objects.get(username='muhsin')
            if project.review_document and review_doc:
                replace_file(project.review_document, review_doc)
            else:
                project.review_document = review_doc
            project.review_description = request.POST.get("review_description")
            project.status = request.POST.get("status")
            project.save()
            if project.status == "APPROVED":
                try:
                    send_mail(
                        subject=f"Project Approved: {project.project_code}",
                        message=(
                            f"Your project has been approved.\n\n"
                            f"Project Code: {project.project_code}\n"
                            f"Description: {project.description}"
                        ),
                        from_email=None,  # uses DEFAULT_FROM_EMAIL
                        recipient_list=[project.uploaded_by.email],
                        fail_silently=False,
                    )
                except Exception as e:
                    print(f"Project approved but failed to send email: {e}")
            else:
                try:
                    send_mail(
                        subject=f"Review document of Project is Uploaded: {project.project_code}",
                        message=(
                            f"A Review document of Project has been uploaded.\n\n"
                            f"Project Code: {project.project_code}\n"
                            f"Description: {project.review_description}"
                        ),
                        from_email=None,  # uses DEFAULT_FROM_EMAIL
                        recipient_list=[project.uploaded_by.email],
                        fail_silently=False,
                    )
                except Exception as e:
                    print(f"Review document uploaded but failed to send email: {e}")
            messages.success(request, f"Review for {project.project_code} saved.")

        except Project.DoesNotExist:
            messages.error(request, "Project not found.")
        except User.DoesNotExist:
            messages.error(request, "Reviewer account not found.")
        except Exception as e:
            messages.error(request, f"Something went wrong while saving the review: {e}")

    return redirect("dashboard")

def re_upload_doc(request):

    if request.method == "POST":
        try:
            project = Project.objects.get(pk=request.POST["project_id"])
            re_upload_file = request.FILES.get("project_document")
            if re_upload_file:
                replace_file(project.project_document, re_upload_file)
            project.description = request.POST.get("edit_description")
            project.status = "READY"
            project.save()
            try:
                send_mail(
                    subject=f"Updated version of Project Uploaded: {project.project_code}",
                    message=(
                        f"A Updated version of Project has been uploaded.\n\n"
                        f"Project Code: {project.project_code}\n"
                        f"Uploaded By: {project.uploaded_by.get_full_name()}\n"
                        f"Description: {project.description}"
                    ),
                    from_email=None,  # uses DEFAULT_FROM_EMAIL
                    recipient_list=["muhsinsj633@gmail.com","Safestepsafety@gmail.com"],  
                    fail_silently=False,
                )
            except Exception as e:
                print(f"Project re-uploaded but failed to send email: {e}")
            messages.success(request, f"Project {project.project_code} updated.")

        except Project.DoesNotExist:
            messages.error(request, "Project not found.")
        except Exception as e:
            messages.error(request, f"Something went wrong while re-uploading: {e}")

    return redirect("dashboard")


# --------------------------------------------------------------------------
# Turnitin report upload (AI + Similarity)
# --------------------------------------------------------------------------

def _find_project(filename, analysis):
    """Match by the submitted file name printed on the Turnitin cover,
    then fall back to the first token of the uploaded filename."""
    candidates = []
    cover_name = (analysis.get("cover") or {}).get("file_name") or ""
    if cover_name:
        candidates.append(os.path.splitext(cover_name)[0].strip())
    candidates.append(re.split(r"[_\-\s.]", os.path.splitext(filename)[0])[0])

    for code in candidates:
        if code:
            project = Project.objects.filter(project_code__iexact=code).first()
            if project:
                return project
    return None


def _fallback_kind(filename):
    """Only used if the PDF text couldn't be read (e.g. scanned PDF).
    Returns "similarity", "ai", or None if the filename gives no hint."""
    name = filename.lower()
    if "sim" in name or "plag" in name:
        return "similarity"
    if re.search(r"(^|[_\-\s.])ai([_\-\s.]|$)", name):
        return "ai"
    return None


# --------------------------------------------------------------------------
# Automatic approve / reject based on the Turnitin numbers
# --------------------------------------------------------------------------

def _report_limits():
    """Limits live in settings.py so you can change them without touching code:
        REPORT_SIMILARITY_MAX = 25   # similarity % allowed
        REPORT_AI_MAX = 20           # AI % allowed (Turnitin hides anything under 20%)
    """
    return (
        getattr(settings, "REPORT_SIMILARITY_MAX", 25),
        getattr(settings, "REPORT_AI_MAX", 20),
    )


def _evaluate_reports(project):
    """Returns (approved: bool, reasons: list[str]), or None when we don't yet
    have BOTH a similarity number and an AI number to decide with."""
    sim_max, ai_max = _report_limits()

    has_sim = project.similarity_pct is not None
    has_ai = project.ai_pct is not None or project.ai_below_threshold
    if not (has_sim and has_ai):
        return None

    reasons = []
    if project.similarity_pct > sim_max:
        reasons.append(f"Similarity is {project.similarity_pct}%")
    if project.ai_pct is not None and project.ai_pct > ai_max:
        reasons.append(f"AI content is {project.ai_pct}%")

    return (not reasons), reasons


def _report_summary(project):
    ai = f"{project.ai_pct}%" if project.ai_pct is not None else "below 20%"
    return f"Similarity: {project.similarity_pct}%, AI: {ai}"


def _notify_author(project, approved, reasons):
    """Email the author the automatic decision. Returns True if sent."""
    author_email = getattr(project.uploaded_by, "email", "")
    if not author_email:
        return False

    if approved:
        subject = f"Project Approved: {project.project_code}"
        body = (
            f"Your project has been approved.\n\n"
            f"Project Code: {project.project_code}\n"
            f"Description: {project.description}\n"
            f"Report results: {_report_summary(project)}\n"
        )
    else:
        subject = f"Project Rejected: {project.project_code}"
        body = (
            f"Your project has been rejected based on its report results.\n\n"
            f"Project Code: {project.project_code}\n"
            f"Description: {project.description}\n"
            f"Report results: {_report_summary(project)}\n\n"
            f"Reason(s):\n" + "\n".join(f"- {r}" for r in reasons) + "\n\n"
            f"Please revise the document and upload it again."
        )

    try:
        send_mail(
            subject=subject,
            message=body,
            from_email=None,  # uses DEFAULT_FROM_EMAIL
            recipient_list=[author_email],
            fail_silently=False,
        )
        return True
    except Exception as e:
        print(f"Auto-review email failed for {project.project_code}: {e}")
        return False


def _auto_decide(project):
    """Set APPROVED / REJECTED from the report numbers and email the author.
    Returns a short result string for the on-screen message, or None if no decision
    could be made. An already APPROVED project is never changed automatically."""
    if project.status == "APPROVED":
        return None

    result = _evaluate_reports(project)
    if result is None:
        return None

    approved, reasons = result
    project.status = "APPROVED" if approved else "REJECTED"

    # Show the reason in Review Comments, but never overwrite a human reviewer's text.
    auto_text = "Auto-review: " + ("within limits." if approved else "; ".join(reasons) + ".")
    if not project.review_description or project.review_description.startswith("Auto-review:"):
        project.review_description = auto_text

    project.save()
    emailed = _notify_author(project, approved, reasons)

    outcome = "approved" if approved else "rejected"
    note = "" if emailed else " (email NOT sent: no author email or mail error)"
    return f"{project.project_code} auto-{outcome} ({_report_summary(project)}){note}"


MAX_ZIP_ENTRIES = 200
MAX_ZIP_UNCOMPRESSED = 200 * 1024 * 1024   # 200 MB total, guards against zip bombs


def _collect_report_files(uploaded_files):
    """Flatten the upload into [(filename, bytes)] of PDFs.
    Accepts PDFs and .zip archives (zips may contain a mix of AI + Similarity PDFs,
    in sub-folders too). Returns (items, skipped_names)."""
    items, skipped = [], []

    for f in uploaded_files:
        name = f.name
        if name.lower().endswith(".zip"):
            try:
                with zipfile.ZipFile(f) as zf:
                    infos = [i for i in zf.infolist() if not i.is_dir()]
                    if len(infos) > MAX_ZIP_ENTRIES or \
                            sum(i.file_size for i in infos) > MAX_ZIP_UNCOMPRESSED:
                        skipped.append(f"{name} (zip too large)")
                        continue
                    for info in infos:
                        base = os.path.basename(info.filename)
                        if (not base or base.startswith(".")
                                or "__MACOSX" in info.filename
                                or not base.lower().endswith(".pdf")):
                            if base and not base.startswith("."):
                                skipped.append(f"{name}/{base}")
                            continue
                        items.append((base, zf.read(info)))
            except zipfile.BadZipFile:
                skipped.append(f"{name} (not a valid zip)")
        elif name.lower().endswith(".pdf"):
            items.append((name, f.read()))
        else:
            skipped.append(name)

    return items, skipped


def upload_reports(request):
    if request.method != "POST":
        return redirect("dashboard")

    uploaded = request.FILES.getlist("report_files")
    if not uploaded:
        messages.error(request, "Please select at least one report file or zip.")
        return redirect("dashboard")

    items, skipped = _collect_report_files(uploaded)
    if not items:
        messages.error(request, "No PDF reports found in the upload.")
        return redirect("dashboard")

    field_map = {"similarity": "similarity_report", "ai": "ai_report"}
    matched, unmatched, unread, duplicates, undetermined = [], [], [], [], []
    decisions = []
    touched = set()       # projects that got a report in THIS upload
    seen = set()          # (project id, kind) already attached in THIS upload

    for filename, data in items:
        try:
            analysis = analyse_report(data)

            project = _find_project(filename, analysis)
            if not project:
                unmatched.append(filename)
                continue

            kind = analysis["kind"] or _fallback_kind(filename)
            if kind is None:
                undetermined.append(filename)
                continue

            # Two PDFs of the same kind resolving to the same project in one upload
            # is ambiguous: keep the first, tell the user about the rest.
            if (project.pk, kind) in seen:
                duplicates.append(f"{filename} -> {project.project_code} {kind}")
                continue
            seen.add((project.pk, kind))

            new_file = ContentFile(data, name=filename)
            field_name = field_map[kind]
            field = getattr(project, field_name)

            if field:
                replace_file(field, new_file)
            else:
                setattr(project, field_name, new_file)

            got_number = apply_to_project(project, analysis)
            project.save()
            touched.add(project.pk)

            label = f"{project.project_code} {kind}"
            if got_number:
                if kind == "similarity":
                    label += f" ({project.similarity_pct}%)"
                else:
                    label += f" ({project.ai_pct}%)" if project.ai_pct is not None else " (<20%)"
            else:
                unread.append(filename)
            matched.append(label)

        except Exception as e:
            messages.error(request, f"Failed to process {filename}: {e}")

    # Decide once per project, AFTER every file is processed, so a project whose
    # AI and Similarity reports arrive in the same zip is judged on both numbers.
    print("UPLOAD:", "matched=", matched, "unread=", unread,
      "unmatched=", unmatched, "undetermined=", undetermined,
      "touched=", touched)
    
    for pk in touched:
        try:
            outcome = _auto_decide(Project.objects.get(pk=pk))
            if outcome:
                decisions.append(outcome)
        except Exception as e:
            messages.error(request, f"Auto-review failed: {e}")

    if matched:
        messages.success(request, f"{len(matched)} report(s) attached: {', '.join(matched)}")
    if decisions:
        messages.info(request, "Automatic review: " + "; ".join(decisions))
    if duplicates:
        messages.warning(
            request,
            "Skipped duplicates (same project and report type already attached in this upload): "
            + "; ".join(duplicates)
        )
    if unread:
        messages.warning(request, f"Attached, but couldn't read the percentage from: {', '.join(unread)}")
    if unmatched:
        messages.warning(request, f"No matching project for: {', '.join(unmatched)}")
    if undetermined:
        messages.warning(
            request,
            f"Skipped, couldn't tell if AI or Similarity report: {', '.join(undetermined)}"
        )
    if skipped:
        messages.warning(request, f"Ignored (not PDF): {', '.join(skipped)}")

    return redirect("dashboard")


# --------------------------------------------------------------------------
# Approved projects
# --------------------------------------------------------------------------

def approve_dashboard(request):
    approved_projects = Project.objects.filter(status="APPROVED").order_by("-id")
    authors = User.objects.filter(role="AUTHOR").order_by("-id")

    uploaded_by = request.GET.get("uploaded_by")

    if uploaded_by:
        approved_projects = approved_projects.filter(
            uploaded_by_id=uploaded_by
        )
        
    return render(
        request,
        "approved_dashboard.html",
        context={
            "approved_projects": approved_projects,
            "authors": authors,
        }
    )
    
def update_given_to(request):
    if request.method == "POST":
        try:
            project_id = request.POST.get("project_id")
            given_to = request.POST.get("given_to")
            leaner = request.POST.get("leaner_no")

            project = Project.objects.get(pk=project_id)
            project.given_to = given_to
            project.leaner_no = leaner
            project.save()

            messages.success(request, f"Project {project.project_code} is Given To {project.given_to}.")

        except Project.DoesNotExist:
            messages.error(request, "Project not found.")
        except Exception as e:
            messages.error(request, f"Something went wrong while updating: {e}")

    return redirect("approve_dashboard")


def _zip_response(projects, zip_name):
    buffer = BytesIO()

    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
        for project in projects:
            if project.project_document:
                file_path = project.project_document.path
                if os.path.exists(file_path):
                    zip_file.write(file_path, arcname=os.path.basename(file_path))

    buffer.seek(0)

    response = HttpResponse(buffer.getvalue(), content_type="application/zip")
    response["Content-Disposition"] = f'attachment; filename="{zip_name}"'
    return response


def download_all_files(request):
    approved_projects = Project.objects.filter(status="APPROVED").order_by("-id")
    return _zip_response(approved_projects, "Approved_Documents.zip")


def download_all_ready_files(request):
    ready_projects = Project.objects.filter(status="READY").order_by("-id")
    return _zip_response(ready_projects, "Ready_Documents.zip")
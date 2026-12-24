"""
Internships: opportunities and applications at every pipeline stage, and three interns at
different points of the programme, all driven through the real portal views.

  * Applicants: draft, submitted with fee unpaid, fee paid and scored, interview booked, offer
    pending, rejected, withdrawn.
  * Intern in onboarding: offer accepted, checklist partly done.
  * Active intern: project, milestones, tasks in every board column, a submission sent back for
    revision and resubmitted, an approved one, weekly reports approved and returned, attendance,
    leave, learning, mentoring, mid-point evaluation.
  * Alumnus: a finished time-based internship, completion approved, a valid certificate and a
    revoked one, so certificate verification shows both outcomes.
"""

from __future__ import annotations

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from demo_data.runner import pdf_file


def seed(ctx):
    from internships.models import (
        CertificateTemplate,
        EvaluationCriterion,
        InternEvaluation,
        InternProject,
        InternshipApplication,
        InternshipCategory,
        InternshipEnrollment,
        InternshipOffer,
        InternshipOpportunity,
        InternshipProgram,
        InternTask,
        InterviewSchedule,
        IssuedCertificate,
        LearningResource,
        ProjectMilestone,
        SubmissionVersion,
        WeeklyReport,
        WorkSubmission,
    )
    from workspace.models import Department

    today = timezone.localdate()
    dept = Department.objects.filter(code="RES").first() or Department.objects.first()
    ctx.expect(dept is not None, "No departments: run seed_multition first.")
    hybrid_program = (
        InternshipProgram.objects.filter(
            default_category=InternshipCategory.HYBRID
        ).first()
        or InternshipProgram.objects.first()
    )
    ctx.expect(
        hybrid_program is not None,
        "No internship programmes: run seed_internships first.",
    )
    sup, mentor = ctx.user("supervisor"), ctx.user("mentor")

    # ------------------------------------------------------------------ opportunities
    def opportunity(
        title,
        category,
        status,
        *,
        opens=-5,
        closes=30,
        start=14,
        end=98,
        fee="10.00",
        visibility="public",
    ):
        existing = InternshipOpportunity.objects.filter(title=title).first()
        if existing:
            return existing
        ctx.as_user("recruiter").post(
            reverse("internships:opportunity_create"),
            {
                "title": title,
                "program": str(hybrid_program.pk),
                "department": str(dept.pk),
                "category": category,
                "visibility": visibility,
                "status": status,
                "technical_specialization": "Clinical signal processing",
                "description": f"{title}: work on a supervised clinical AI project with a named mentor.",
                "objectives": "Deliver a validated, documented component used by the research team.",
                "responsibilities": "Write code with tests, document results, present weekly progress.",
                "expected_learning_outcomes": "Reproducible clinical ML, validation, research communication.",
                "required_skills": "Python, statistics, Git",
                "academic_qualifications": "BSc in progress or complete",
                "eligibility_requirements": "Available for 35 hours a week",
                "interview_requirements": "Technical interview",
                "available_positions": 3,
                "open_date": (today + timedelta(days=opens)).isoformat(),
                "close_date": (today + timedelta(days=closes)).isoformat(),
                "expected_start_date": (today + timedelta(days=start)).isoformat(),
                "expected_end_date": (today + timedelta(days=end)).isoformat(),
                "duration_label": "12 weeks",
                "work_arrangement": InternshipOpportunity.WorkArrangement.HYBRID,
                "location": "Nairobi / Remote",
                "time_zone": "Africa/Nairobi",
                "working_hours": "35 hours a week",
                "compensation_type": InternshipOpportunity.CompensationType.STIPEND,
                "compensation_details": "Monthly stipend",
                "application_fee_amount": fee,
                "application_fee_currency": "USD",
                "assigned_recruitment_officer": str(ctx.user("recruiter").pk),
                "default_supervisor": str(sup.pk),
            },
        )
        opp = InternshipOpportunity.objects.filter(title=title).first()
        ctx.expect(opp is not None, f'Opportunity "{title}" was not created')
        return opp

    open_hybrid = opportunity(
        "Cardiology AI Research Intern",
        InternshipCategory.HYBRID,
        InternshipOpportunity.Status.PUBLISHED,
    )
    open_time = opportunity(
        "Clinical Data Engineering Intern (Time-Based)",
        InternshipCategory.TIME_BASED,
        InternshipOpportunity.Status.PUBLISHED,
    )
    opportunity(
        "Medical Imaging Annotation Intern",
        InternshipCategory.PROJECT_BASED,
        InternshipOpportunity.Status.DRAFT,
    )
    opportunity(
        "Health Economics Research Intern",
        InternshipCategory.TIME_BASED,
        InternshipOpportunity.Status.PAUSED,
    )
    opportunity(
        "Bioinformatics Summer Intern 2026",
        InternshipCategory.PROJECT_BASED,
        InternshipOpportunity.Status.CLOSED,
        opens=-120,
        closes=-60,
        start=-50,
        end=-5,
    )
    ctx.log("opportunities (published, draft, paused, closed)")

    # ------------------------------------------------------------------ applications
    def apply(key, opp, *, draft=False, pay=True):
        client = ctx.as_user(key)
        user = ctx.user(key)
        client.post(
            reverse("internships:opportunity_apply", kwargs={"slug": opp.slug}),
            {
                "save_mode": "draft" if draft else "submit",
                "full_legal_name": user.full_name,
                "email": user.email,
                "phone": "+254700000000",
                "country": "Kenya",
                "location": "Nairobi",
                "time_zone": "Africa/Nairobi",
                "institution": "Jomo Kenyatta University of Agriculture and Technology",
                "course_specialization": "Biomedical Engineering",
                "academic_level": "BSc",
                "technical_skills": "Python, pandas, scikit-learn, Git",
                "relevant_experience": "Built a heart-sound classifier for a final-year project.",
                "motivation_statement": "I want to build clinical tools that are validated on the patients who will use them.",
                "preferred_category": opp.category,
                "cv_file": pdf_file("cv.pdf", user.full_name, "Curriculum vitae"),
                "cover_letter_file": pdf_file(
                    "cover_letter.pdf", user.full_name, "Cover letter"
                ),
            },
        )
        app = InternshipApplication.objects.filter(
            opportunity=opp, applicant=user
        ).first()
        ctx.expect(app is not None, f"Application for {key} was not created")
        if pay and not draft:
            url = reverse(
                "internships:applicant_application_detail",
                kwargs={"application_number": app.application_number},
            )
            client.post(url, {"action": "pay_fee_online"})
            client.post(url, {"action": "sandbox_settle_fee"})
            app.refresh_from_db()
            ctx.expect(
                app.fee_status == InternshipApplication.FeeStatus.PAID,
                f"Fee for {app.application_number} not settled",
            )
        return app

    def review_url(app):
        return reverse(
            "internships:recruitment_application_review",
            kwargs={"application_number": app.application_number},
        )

    def detail_url(app):
        return reverse(
            "internships:applicant_application_detail",
            kwargs={"application_number": app.application_number},
        )

    def score(app, rec="yes", scores=("84", "78", "81", "80")):
        ctx.as_user("recruiter").post(
            review_url(app),
            {
                "action": "save_review",
                **{f"crit_score_{i}": s for i, s in enumerate(scores)},
                "recommendation": rec,
                "private_notes": "Solid fundamentals; interview to probe clinical reasoning.",
            },
        )

    def status(app, value):
        ctx.as_user("recruiter").post(
            review_url(app), {"action": "update_pipeline_status", "status": value}
        )
        app.refresh_from_db()

    def interview(app, *, days=3, respond=True, outcome=None):
        ctx.as_user("recruiter").post(
            review_url(app),
            {
                "action": "schedule_interview",
                "interview_type": InterviewSchedule.InterviewType.ONLINE,
                "scheduled_at": (timezone.now() + timedelta(days=days)).strftime(
                    "%Y-%m-%dT%H:%M"
                ),
                "time_zone": "Africa/Nairobi",
                "location_or_url": "https://meet.example.org/multition-interview",
                "panel_members": [str(ctx.user("recruiter").pk), str(sup.pk)],
                "questions_text": "Walk us through a model you validated. How would you detect data leakage?",
            },
        )
        iv = InterviewSchedule.objects.filter(application=app).order_by("-pk").first()
        ctx.expect(
            iv is not None, f"Interview for {app.application_number} not scheduled"
        )
        if respond:
            ctx.as_user(app.applicant_key).post(
                detail_url(app),
                {
                    "action": "respond_interview",
                    "interview_id": str(iv.pk),
                    "applicant_response": InterviewSchedule.ApplicantResponse.ACCEPTED,
                    "applicant_response_notes": "I will attend.",
                },
            )
        if outcome:
            ctx.as_user("recruiter").post(
                review_url(app),
                {
                    "action": "record_interview_outcome",
                    "interview_id": str(iv.pk),
                    "score": "88",
                    "outcome": outcome,
                    "private_notes": "Clear, careful reasoning.",
                },
            )
        return iv

    def offer(app, *, start, end, deadline=7):
        ctx.as_user("recruiter").post(
            review_url(app),
            {
                "action": "issue_offer",
                "department": str(dept.pk),
                "supervisor": str(sup.pk),
                "work_arrangement": "remote",
                "start_date": start.isoformat(),
                "end_date": end.isoformat(),
                "compensation_summary": "Monthly research stipend",
                "terms_and_conditions": "Standard Multition Health Tech internship terms.",
                "agreement_version": "v2.0",
                "acceptance_deadline": (today + timedelta(days=deadline)).isoformat(),
            },
        )
        ctx.expect(
            InternshipOffer.objects.filter(application=app).exists(),
            f"No offer issued for {app.application_number}",
        )

    def hire(key, opp, *, start, end):
        app = apply(key, opp)
        app.applicant_key = key
        score(app, "strong_yes", ("92", "88", "90", "86"))
        status(app, InternshipApplication.Status.SHORTLISTED)
        interview(
            app,
            days=-max(1, (today - start).days + 5) if start < today else 2,
            outcome=InterviewSchedule.Outcome.RECOMMENDED,
        )
        offer(app, start=start, end=end)
        ctx.as_user(key).post(detail_url(app), {"action": "accept_offer"})
        enr = InternshipEnrollment.objects.filter(application=app).first()
        ctx.expect(enr is not None, f"{key} was not enrolled after accepting the offer")
        ctx.as_user("coordinator").post(
            reverse("internships:admin_dashboard"),
            {
                "action": "assign_supervisor_mentor",
                "enrollment_id": str(enr.pk),
                "department_id": str(dept.pk),
                "supervisor_id": str(sup.pk),
                "mentor_id": str(mentor.pk),
            },
        )
        return enr

    def onboard(enr, key, *, partial=False):
        url = reverse(
            "internships:intern_onboarding",
            kwargs={"reference_number": enr.reference_number},
        )
        records = list(
            enr.onboarding_records.select_related("requirement").order_by(
                "requirement__display_order"
            )
        )
        for i, rec in enumerate(records):
            if partial and i >= 2:
                break
            data = {"record_id": str(rec.pk), "notes": "Read and agreed."}
            if rec.requirement.requirement_type == "identity_document":
                data["document_file"] = pdf_file(
                    "student_id.pdf", "Student identity card"
                )
            ctx.as_user(key).post(url, data)
        enr.refresh_from_db()

    # Applicants at each stage (the active intern's opportunity is the busiest pipeline).
    apply("applicant_draft", open_hybrid, draft=True)
    apply("applicant_unpaid", open_hybrid, pay=False)
    paid = apply("applicant_paid", open_hybrid)
    paid.applicant_key = "applicant_paid"
    score(paid)
    status(paid, InternshipApplication.Status.UNDER_REVIEW)

    booked = apply("applicant_interview", open_hybrid)
    booked.applicant_key = "applicant_interview"
    score(booked, "yes")
    status(booked, InternshipApplication.Status.SHORTLISTED)
    interview(booked, days=4)

    pending_offer = apply("applicant_offer", open_time)
    pending_offer.applicant_key = "applicant_offer"
    score(pending_offer, "strong_yes")
    status(pending_offer, InternshipApplication.Status.SHORTLISTED)
    interview(pending_offer, days=-3, outcome=InterviewSchedule.Outcome.RECOMMENDED)
    offer(
        pending_offer,
        start=today + timedelta(days=21),
        end=today + timedelta(days=105),
        deadline=5,
    )

    rejected = apply("applicant_rejected", open_hybrid)
    rejected.applicant_key = "applicant_rejected"
    score(rejected, "no", ("55", "60", "48", "52"))
    status(rejected, InternshipApplication.Status.REJECTED)

    withdrawn = apply("applicant_withdrawn", open_time)
    ctx.as_user("applicant_withdrawn").post(
        detail_url(withdrawn),
        {"action": "withdraw_application", "body": "I accepted a full-time role."},
    )
    ctx.log(
        "applications (draft, unpaid, in review, interview, offer, rejected, withdrawn)"
    )

    # ------------------------------------------------------------------ intern in onboarding
    enr_onb = hire(
        "intern_onboarding",
        open_hybrid,
        start=today + timedelta(days=3),
        end=today + timedelta(days=87),
    )
    onboard(enr_onb, "intern_onboarding", partial=True)
    ctx.log(
        f"onboarding intern {enr_onb.reference_number} ({enr_onb.get_status_display()})"
    )

    # ------------------------------------------------------------------ active intern
    enr = hire(
        "intern_active",
        open_hybrid,
        start=today - timedelta(days=35),
        end=today + timedelta(days=49),
    )
    onboard(enr, "intern_active")
    ctx.expect(
        enr.status == InternshipEnrollment.Status.ACTIVE,
        f"Active intern not activated (status {enr.status})",
    )

    ctx.as_user("supervisor").post(
        reverse("internships:supervisor_dashboard"),
        {
            "action": "create_project",
            "title": "ECG Arrhythmia Classifier: External Validation",
            "department": str(dept.pk),
            "supervisor": str(sup.pk),
            "mentor": str(mentor.pk),
            "category": InternshipCategory.HYBRID,
            "priority": InternProject.Priority.HIGH,
            "start_date": (today - timedelta(days=30)).isoformat(),
            "target_completion_date": (today + timedelta(days=45)).isoformat(),
            "required_technologies": "Python, PyTorch, WFDB",
            "description": "Validate the single-lead arrhythmia model on held-out sites and document failure modes.",
            "objectives": "Sensitivity of at least 92 percent on each site with calibrated thresholds.",
            "expected_outcomes": "Validation report, reproducible notebook, merged pipeline code.",
            "completion_criteria": "Report approved by the supervisor and code merged.",
            "status": InternProject.Status.IN_PROGRESS,
        },
    )
    project = InternProject.objects.get(
        title="ECG Arrhythmia Classifier: External Validation"
    )
    prj_url = reverse(
        "internships:project_workspace",
        kwargs={"reference_number": project.reference_number},
    )
    ctx.as_user("supervisor").post(
        prj_url,
        {
            "action": "add_member",
            "enrollment_id": str(enr.pk),
            "role_title": "ML Intern",
            "assigned_responsibilities": "Preprocessing, evaluation and the validation report",
        },
    )
    for title, days, weight in (
        ("Baseline metrics on site A", -10, "30"),
        ("Held-out validation on sites B and C", 14, "40"),
        ("Final validation report", 40, "30"),
    ):
        ctx.as_user("supervisor").post(
            prj_url,
            {
                "action": "add_milestone",
                "title": title,
                "description": title,
                "deliverable_description": "Report and code",
                "due_date": (today + timedelta(days=days)).isoformat(),
                "weight_pct": weight,
            },
        )
    milestones = list(
        ProjectMilestone.objects.filter(project=project).order_by("due_date")
    )
    ctx.as_user("supervisor").post(
        prj_url, {"action": "toggle_milestone", "milestone_id": str(milestones[0].pk)}
    )
    ctx.as_user("supervisor").post(
        prj_url,
        {
            "action": "add_learning_resource",
            "title": "Clinical ECG data handling and privacy",
            "resource_type": LearningResource.ResourceType.DOCUMENT,
            "description": "Required reading before touching patient data.",
            "external_url": "https://www.physionet.org/about/citi-course/",
            "skill_tag": "Data governance",
            "is_mandatory": "on",
        },
    )

    task_specs = [
        ("Implement bandpass filter and QRS detector", "approved", -20),
        ("Write baseline evaluation notebook", "revise", -6),
        ("Compute per-site sensitivity and calibration", "submitted", 4),
        ("Add subgroup audit by sex and age band", "in_progress", 10),
        ("Draft limitations section", "assigned", 18),
    ]
    tasks = {}
    for title, _, due in task_specs:
        ctx.as_user("supervisor").post(
            prj_url,
            {
                "action": "create_task",
                "assigned_enrollment": str(enr.pk),
                "milestone": str(milestones[0 if due < 0 else 1].pk),
                "title": title,
                "priority": InternProject.Priority.HIGH,
                "start_date": (today - timedelta(days=28)).isoformat(),
                "due_date": (today + timedelta(days=due)).isoformat(),
                "estimated_hours": "12.0",
                "description": title,
                "instructions": "Include tests and a short README.",
            },
        )
        tasks[title] = InternTask.objects.get(project=project, title=title)

    def submit_work(task, label):
        ctx.as_user("intern_active").post(
            reverse("internships:task_detail", kwargs={"task_code": task.task_code}),
            {
                "action": "submit_work",
                "title": label,
                "description": f"{label}: results and code.",
                "repository_url": "https://github.com/example/ecg-validation/pull/12",
                "intern_comments": "Ready for review.",
                "contribution_declaration": "All code and analysis are my own work.",
                "attachments": [pdf_file("report.pdf", label)],
            },
        )
        return WorkSubmission.objects.filter(task=task).order_by("-pk").first()

    def review(sub, decision, feedback):
        version = sub.versions.order_by("-version_number").first()
        ctx.as_user("supervisor").post(
            reverse(
                "internships:submission_detail",
                kwargs={"submission_code": sub.submission_code},
            ),
            {
                "action": "review_version",
                "version_id": str(version.pk),
                "decision": decision,
                "feedback_to_intern": feedback,
            },
        )

    for title, state, _ in task_specs:
        task = tasks[title]
        if state == "in_progress":
            ctx.as_user("intern_active").post(
                reverse(
                    "internships:task_detail", kwargs={"task_code": task.task_code}
                ),
                {"action": "update_task_status", "status": "in_progress"},
            )
        elif state in {"approved", "revise", "submitted"}:
            sub = submit_work(task, title)
            ctx.expect(sub is not None, f'No submission for "{title}"')
            if state == "approved":
                review(
                    sub,
                    SubmissionVersion.Decision.APPROVED,
                    "Clean implementation with good tests.",
                )
            elif state == "revise":
                # Sent back and still waiting on the intern: fills the "Revision required" column.
                review(
                    sub,
                    SubmissionVersion.Decision.REVISION_REQUIRED,
                    "Please add the confusion matrix and a false-negative breakdown.",
                )
            elif state == "submitted":
                # Sent back once, then resubmitted as v2: shows the version history.
                review(
                    sub,
                    SubmissionVersion.Decision.REVISION_REQUIRED,
                    "Report the calibration slope for each site, not just ECE.",
                )
                ctx.as_user("intern_active").post(
                    reverse(
                        "internships:submission_detail",
                        kwargs={"submission_code": sub.submission_code},
                    ),
                    {
                        "action": "submit_revision",
                        "title": title,
                        "description": "Added per-site calibration slopes and intercepts.",
                        "repository_url": "https://github.com/example/ecg-validation/pull/14",
                        "intern_comments": "All comments addressed.",
                        "attachments": [pdf_file("report_v2.pdf", title, "Version 2")],
                    },
                )
        ctx.as_user("intern_active").post(
            reverse("internships:task_detail", kwargs={"task_code": task.task_code}),
            {
                "action": "post_task_comment",
                "body": "Progress update posted in the project channel.",
            },
        )

    reports_url = reverse(
        "internships:intern_reports", kwargs={"reference_number": enr.reference_number}
    )
    for weeks_ago in (4, 3, 2, 1):
        start = today - timedelta(days=7 * weeks_ago)
        ctx.as_user("intern_active").post(
            reports_url,
            {
                "period_start": start.isoformat(),
                "period_end": (start + timedelta(days=6)).isoformat(),
                "tasks_completed": "Filtering, QRS detection and unit tests.",
                "tasks_in_progress": "Per-site evaluation.",
                "work_submitted_summary": "Two pull requests merged.",
                "skills_learned": "Signal filtering, calibration curves",
                "challenges_encountered": "Noisy leads at site B.",
                "solutions_attempted": "Wavelet denoising before detection.",
                "hours_worked": "34.0",
                "next_period_plans": "Subgroup audit.",
            },
        )
    reports = list(WeeklyReport.objects.filter(enrollment=enr).order_by("period_start"))
    enr_url = reverse(
        "internships:supervisor_intern_detail",
        kwargs={"reference_number": enr.reference_number},
    )
    for rep, rep_status, feedback in zip(
        reports,
        ("approved", "approved", "correction_required"),
        (
            "Good progress.",
            "Clear and well evidenced.",
            "Please quantify the noise problem.",
        ),
    ):
        ctx.as_user("supervisor").post(
            enr_url,
            {
                "action": "review_weekly_report",
                "report_id": str(rep.pk),
                "status": rep_status,
                "supervisor_feedback": feedback,
            },
        )

    att_url = reverse(
        "internships:intern_attendance",
        kwargs={"reference_number": enr.reference_number},
    )
    for days_ago, att_status in (
        (5, "present"),
        (4, "present"),
        (3, "remote_activity"),
        (2, "present"),
        (1, "excused"),
    ):
        ctx.as_user("intern_active").post(
            att_url,
            {
                "action": "log_attendance",
                "work_date": (today - timedelta(days=days_ago)).isoformat(),
                "check_in": "08:30",
                "check_out": "16:45",
                "hours_logged": "8.0",
                "status": att_status,
                "notes": "Validation work",
            },
        )
    ctx.as_user("intern_active").post(
        att_url,
        {
            "action": "request_leave",
            "start_date": (today + timedelta(days=12)).isoformat(),
            "end_date": (today + timedelta(days=13)).isoformat(),
            "reason": "University examination.",
        },
    )
    ctx.as_user("intern_active").post(
        att_url,
        {
            "action": "request_leave",
            "start_date": (today - timedelta(days=15)).isoformat(),
            "end_date": (today - timedelta(days=15)).isoformat(),
            "reason": "Medical appointment.",
        },
    )
    for record in enr.attendance_records.order_by("work_date")[:3]:
        ctx.as_user("supervisor").post(
            enr_url, {"action": "approve_attendance", "attendance_id": str(record.pk)}
        )
    past_leave = enr.leave_requests.order_by("start_date").first()
    if past_leave:
        ctx.as_user("supervisor").post(
            enr_url,
            {
                "action": "decide_leave",
                "leave_id": str(past_leave.pk),
                "status": "approved",
                "decision_notes": "Approved.",
            },
        )
    ctx.as_user("supervisor").post(
        enr_url,
        {
            "action": "log_mentoring_session",
            "project": str(project.pk),
            "session_date": (today - timedelta(days=7)).isoformat(),
            "topic": "Reading calibration plots",
            "summary": "Walked through reliability diagrams and ECE.",
            "action_items": "Re-run calibration per site.",
        },
    )
    criteria = list(EvaluationCriterion.objects.filter(is_active=True))
    ctx.as_user("supervisor").post(
        enr_url,
        {
            "action": "record_evaluation",
            "evaluation_type": InternEvaluation.EvaluationType.MIDTERM,
            **{f"crit_{c.pk}": "82" for c in criteria},
            "strengths": "Careful, well-tested code.",
            "areas_for_improvement": "Communicate blockers earlier.",
            "feedback_to_intern": "On track for completion.",
        },
    )
    resource = (
        LearningResource.objects.filter(project=project).first()
        or LearningResource.objects.first()
    )
    if resource:
        ctx.as_user("intern_active").post(
            reverse(
                "internships:intern_learning",
                kwargs={"reference_number": enr.reference_number},
            ),
            {
                "resource_id": str(resource.pk),
                "assessment_score": "90",
                "skills_gained": "Data governance",
            },
        )
    ctx.as_user("intern_active").post(
        reverse("internships:intern_dashboard"),
        {
            "action": "send_direct_message",
            "body": "Could we move Thursday's check-in to Friday morning?",
        },
    )
    ctx.log(
        f"active intern {enr.reference_number} with project {project.reference_number}"
    )

    # ------------------------------------------------------------------ alumnus with certificates
    enr_done = hire(
        "intern_alumni",
        open_time,
        start=today - timedelta(days=100),
        end=today - timedelta(days=7),
    )
    onboard(enr_done, "intern_alumni")
    reports_url = reverse(
        "internships:intern_reports",
        kwargs={"reference_number": enr_done.reference_number},
    )
    for weeks_ago in (12, 8, 4):
        start = today - timedelta(days=7 * weeks_ago)
        ctx.as_user("intern_alumni").post(
            reports_url,
            {
                "period_start": start.isoformat(),
                "period_end": (start + timedelta(days=6)).isoformat(),
                "tasks_completed": "Pipeline for CGM data cleaning.",
                "tasks_in_progress": "Documentation.",
                "work_submitted_summary": "Cleaning pipeline merged.",
                "skills_learned": "Time-series QC",
                "challenges_encountered": "Sensor dropouts.",
                "solutions_attempted": "Gap-aware interpolation.",
                "hours_worked": "35.0",
                "next_period_plans": "Hand-over.",
            },
        )
    done_url = reverse(
        "internships:supervisor_intern_detail",
        kwargs={"reference_number": enr_done.reference_number},
    )
    for rep in WeeklyReport.objects.filter(enrollment=enr_done):
        ctx.as_user("supervisor").post(
            done_url,
            {
                "action": "review_weekly_report",
                "report_id": str(rep.pk),
                "status": "approved",
                "supervisor_feedback": "Approved.",
            },
        )
    ctx.as_user("supervisor").post(
        done_url,
        {
            "action": "record_evaluation",
            "evaluation_type": InternEvaluation.EvaluationType.FINAL,
            **{f"crit_{c.pk}": "90" for c in criteria},
            "strengths": "Independent and rigorous.",
            "areas_for_improvement": "Broaden statistical toolkit.",
            "feedback_to_intern": "Excellent internship.",
            "recommend_completion": "on",
        },
    )
    ctx.as_user("supervisor").post(
        done_url,
        {
            "action": "recommend_completion",
            "recommendation_notes": "All requirements met; recommended for completion.",
        },
    )
    ctx.as_user("director").post(
        reverse("internships:admin_dashboard"),
        {
            "action": "approve_completion",
            "enrollment_id": str(enr_done.pk),
            "approval_notes": "Requirements verified against the checklist.",
        },
    )
    enr_done.refresh_from_db()
    if enr_done.completion_approved_at is None:
        unmet = [
            i["label"]
            for i in enr_done.evaluate_completion_readiness()["items"]
            if not i["passed"]
        ]
        ctx.expect(False, f"Alumnus completion not approved; unmet: {unmet}")
    template = CertificateTemplate.objects.first()
    for cert_type in (
        IssuedCertificate.CertificateType.COMPLETION,
        IssuedCertificate.CertificateType.EXCELLENCE,
    ):
        ctx.as_user("director").post(
            reverse("internships:admin_dashboard"),
            {
                "action": "issue_certificate",
                "enrollment_id": str(enr_done.pk),
                "certificate_type": cert_type,
                "template_id": str(template.pk) if template else "",
            },
        )
    excellence = IssuedCertificate.objects.filter(
        enrollment=enr_done,
        certificate_type=IssuedCertificate.CertificateType.EXCELLENCE,
    ).first()
    if excellence:
        ctx.as_user("director").post(
            reverse("internships:admin_dashboard"),
            {
                "action": "revoke_certificate",
                "certificate_id": str(excellence.pk),
                "revocation_reason": "Issued in error; excellence award not approved by the panel.",
            },
        )
    certs = IssuedCertificate.objects.filter(enrollment=enr_done).count()
    ctx.expect(certs >= 1, "No certificate issued to the alumnus")
    ctx.log(
        f"alumnus {enr_done.reference_number} ({enr_done.get_status_display()}), {certs} certificate(s)"
    )

    apps = InternshipApplication.objects.filter(
        applicant__email__endswith="demo.multition.test"
    )
    by_status = {}
    for value in apps.values_list("status", flat=True):
        by_status[value] = by_status.get(value, 0) + 1
    ctx.record(
        "Internships",
        "applications by status: "
        + ", ".join(f"{k} {v}" for k, v in sorted(by_status.items()))
        + f"; interns: onboarding, active, alumnus ({certs} certificates)",
    )

"""
Research institute, partner portal and deployments.

Builds on what ``seed_multition --demo`` already creates (one study, a published and an
under-review paper, three client deployments). Adds the missing states:

  * research paper submissions in every status, with peer review, decisions and fee payments that
    are pending, paid, waived, failed, expired and refunded;
  * data access requests, researcher applications, grants, publications and model monitoring alerts;
  * a demo partner with study access, review notes, and deployments with active, revoked and
    expired API keys, a revoked licence, devices in every status, failed and queued jobs, and
    invoices that are paid, issued, overdue and void.
"""

from __future__ import annotations

import secrets
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.utils import timezone


def seed(ctx):
    from deployments.billing import (
        generate_deployment_invoice,
        mark_invoice_paid,
        resolve_billing_period,
    )
    from deployments.models import (
        ClientDeployment,
        DeploymentApiKey,
        DeploymentInvoice,
        InferenceJob,
        ModelLicenseCertificate,
        ModelPackage,
        RegisteredEdgeDevice,
    )
    from deployments.tasks import execute_inference_job
    from research.models import (
        DataAccessRequest,
        Dataset,
        EditorialDecision,
        ManuscriptSubmission,
        ModelMonitoringSnapshot,
        ModelVersion,
        PartnerOrganization,
        PartnerReviewNote,
        PartnerStudyAccess,
        PaymentTransaction,
        PeerReviewAssignment,
        Publication,
        ResearchCall,
        ResearcherApplication,
        ResearchGrant,
        ResearchStudy,
    )
    from research.paystack import generate_payment_reference

    u = ctx.users
    now = timezone.now()
    today = timezone.localdate()

    study = (
        ResearchStudy.objects.filter(study_id="STD-CARDIO-000-SYNTH").first()
        or ResearchStudy.objects.first()
    )
    ctx.expect(study is not None, "No research study: run seed_multition --demo first.")
    call = ResearchCall.objects.filter(call_type="abstract_call").first()

    # ------------------------------------------------------------------ paper submissions in every state
    def submission(code, title, status, *, author="author2"):
        sub, created = ManuscriptSubmission.objects.get_or_create(
            submission_code=code,
            defaults={
                "title": title,
                "call": call,
                "status": ManuscriptSubmission.Status.SUBMITTED,
                "abstract": "We report a reproducible evaluation of a clinical AI method with patient-level splits and subgroup analysis.",
                "keywords": "clinical AI, reproducibility",
                "authors_text": f"{u[author].full_name}; Multition Research Group",
                "corresponding_author": u[author]
                if hasattr(ManuscriptSubmission, "corresponding_author")
                else None,
                "corresponding_email": u[author].email,
                "related_study": study,
                "coi_declaration": "None declared.",
                "data_availability_statement": "Synthetic data available on request.",
            },
        )
        return sub, created

    def pay(sub, fee_type, status, amount, *, days_ago=1):
        tx = PaymentTransaction.objects.create(
            reference=generate_payment_reference("MLT-PAY"),
            submission=sub,
            fee_type=fee_type,
            payer_email=sub.corresponding_email,
            amount_usd=Decimal(amount),
            status=PaymentTransaction.Status.PENDING,
        )
        updates = {"status": status}
        if status == "paid":
            updates.update(
                paid_at=now - timedelta(days=days_ago), verified_via_api=True
            )
        elif status == "waived":
            updates.update(
                waiver_reason="Low-income country author waiver.",
                waived_by=u["research_lead"],
                paid_at=now - timedelta(days=days_ago),
            )
        elif status == "refunded":
            updates.update(
                paid_at=now - timedelta(days=days_ago + 3),
                refunded_at=now - timedelta(days=days_ago),
                refund_reference=f"MANUAL-RFD-{tx.reference}",
                refund_reason="Paper withdrawn before review.",
            )
        PaymentTransaction.objects.filter(pk=tx.pk).update(
            created_at=now - timedelta(days=days_ago + 3), **updates
        )

    def review(sub, reviewer_key, rec, *, done=True):
        a, _ = PeerReviewAssignment.objects.get_or_create(
            submission=sub, reviewer=u[reviewer_key], round_number=1
        )
        if done:
            for name, value in (
                ("recommendation", rec),
                ("score_originality", 4),
                ("score_methodology", 4),
                ("score_reproducibility", 3),
                ("score_clarity", 4),
                ("comments_to_author", "Sound study; clarify the cohort exclusions."),
                ("completed_at", now - timedelta(days=2)),
            ):
                setattr(a, name, value)
            a.save()

    def decide(sub, decision, rationale):
        if not EditorialDecision.objects.filter(submission=sub).exists():
            EditorialDecision.objects.create(
                submission=sub,
                editor=u["research_lead"],
                decision=decision,
                rationale=rationale,
            )
        sub.refresh_from_db()

    states = []
    sub, new = submission(
        "MS-DEMO-01", "Silent-Mode Evaluation of an ECG Triage Model", "fee_pending"
    )
    if new:
        ManuscriptSubmission.objects.filter(pk=sub.pk).update(status="fee_pending")
        pay(sub, "abstract_submission", "pending", "25.00", days_ago=0)
        states.append("fee pending")
    sub, new = submission(
        "MS-DEMO-02",
        "Glucose Forecasting with Gradient Boosting on Sparse CGM Data",
        "submitted",
    )
    if new:
        pay(sub, "abstract_submission", "paid", "25.00")
        states.append("submitted")
    sub, new = submission(
        "MS-DEMO-03",
        "Image Quality Gates for Smartphone Fundus Photography",
        "screening",
    )
    if new:
        ManuscriptSubmission.objects.filter(pk=sub.pk).update(status="screening")
        pay(sub, "abstract_submission", "expired", "25.00", days_ago=10)
        pay(sub, "abstract_submission", "paid", "25.00", days_ago=2)
        states.append("screening (one expired checkout, then paid)")
    sub, new = submission(
        "MS-DEMO-04",
        "Benchmarking Foundation Models on African ECG Archives",
        "under_review",
    )
    if new:
        ManuscriptSubmission.objects.filter(pk=sub.pk).update(status="under_review")
        review(sub, "medical_director", "minor_revision")
        review(sub, "ai_engineer", "pending", done=False)
        pay(sub, "abstract_submission", "failed", "25.00", days_ago=6)
        pay(sub, "abstract_submission", "waived", "25.00", days_ago=5)
        states.append("under review (failed payment, then waived)")
    sub, new = submission(
        "MS-DEMO-05",
        "Lead Placement Errors and Their Effect on Automated ECG Reads",
        "revision_requested",
    )
    if new:
        review(sub, "medical_director", "major_revision")
        decide(
            sub, "revise", "Please add a sensitivity analysis excluding paced rhythms."
        )
        states.append("revision requested")
    sub, new = submission(
        "MS-DEMO-06", "Retinal Age Gap as a Cardiovascular Risk Marker", "approved"
    )
    if new:
        review(sub, "medical_director", "accept")
        decide(sub, "accept", "Accepted; publication fee due before release.")
        pay(sub, "publication_fee", "pending", "150.00", days_ago=0)
        states.append("approved, publication fee unpaid")
    sub, new = submission(
        "MS-DEMO-07",
        "Cuffless Blood Pressure from Wrist PPG: A Negative Result",
        "rejected",
    )
    if new:
        review(sub, "medical_director", "reject")
        decide(
            sub,
            "reject",
            "The reference measurements were not synchronised with the PPG signal.",
        )
        states.append("rejected")
    sub, new = submission(
        "MS-DEMO-08",
        "An Open Synthetic ECG Benchmark with Patient-Level Splits",
        "published",
    )
    if new:
        review(sub, "medical_director", "accept")
        decide(sub, "accept", "Accepted.")
        pay(sub, "publication_fee", "paid", "150.00", days_ago=20)
        ManuscriptSubmission.objects.filter(pk=sub.pk).update(
            status="published",
            published_at=now - timedelta(days=18),
            copyediting_status="completed",
        )
        states.append("published")
    sub, new = submission(
        "MS-DEMO-09",
        "Early Warning Scores Recalibrated for High-Altitude Hospitals",
        "retracted",
    )
    if new:
        review(sub, "medical_director", "accept")
        decide(sub, "accept", "Accepted.")
        pay(sub, "publication_fee", "refunded", "150.00", days_ago=40)
        ManuscriptSubmission.objects.filter(pk=sub.pk).update(
            status="retracted",
            published_at=now - timedelta(days=60),
            copyediting_status="completed",
            notice_type="retraction",
            notice_text="Retracted: the altitude cohort overlapped with the training data.",
        )
        states.append("retracted")
    ctx.log("research paper submissions: " + (", ".join(states) or "already present"))

    # ------------------------------------------------------------------ institute records
    datasets = list(Dataset.objects.order_by("dataset_id")[:2])
    for i, (status, days) in enumerate(
        (
            ("pending", 60),
            ("approved", 180),
            ("denied", 30),
            ("revoked", 90),
            ("expired", -5),
        )
    ):
        code = f"DAR-DEMO-{i + 1:02d}"
        if DataAccessRequest.objects.filter(request_code=code).exists() or not datasets:
            continue
        DataAccessRequest.objects.create(
            request_code=code,
            dataset=datasets[i % len(datasets)],
            study=study,
            requester=u[
                (
                    "ai_engineer",
                    "research_lead",
                    "staff_intern",
                    "ai_engineer",
                    "medical_director",
                )[i]
            ],
            justification="Model retraining with the controlled cohort under the approved protocol.",
            status=status,
            expires_at=today + timedelta(days=days),
            dua_verified=status != "pending",
            ethics_verified=status in {"approved", "revoked", "expired"},
            # Never the person who asked.
            reviewed_by=u["cto"] if status != "pending" else None,
            reviewed_at=now - timedelta(days=3) if status != "pending" else None,
            second_approver=u["medical_director"] if status == "approved" else None,
            review_notes={
                "denied": "Justification does not match the approved protocol.",
                "revoked": "Access revoked after the project closed.",
            }.get(status, ""),
        )
    fellowship = ResearchCall.objects.filter(call_type="fellowship").first() or call
    if fellowship:
        for name, stage, score in (
            ("Dr. Abebe Tadesse", "applied", None),
            ("Dr. Chiamaka Eze", "interview", 82),
            ("Dr. Ngozi Okafor", "accepted", 91),
            ("Dr. Thabo Nkosi", "rejected", 54),
        ):
            ResearcherApplication.objects.get_or_create(
                call=fellowship,
                email=f"{name.split()[-1].lower()}@example.org",
                defaults={
                    "full_name": name,
                    "affiliation": "University of Example",
                    "research_interests": "Clinical machine learning; ECG",
                    "stage": stage,
                    "screener_score": score,
                    "cover_note": "I would like to join the cardiometabolic programme.",
                },
            )
    for code, title, status in (
        ("GRT-DEMO-PENDING", "Wearable ECG for rural screening", "pending"),
        ("GRT-DEMO-CLOSED", "Diabetes registry pilot", "completed"),
    ):
        ResearchGrant.objects.get_or_create(
            grant_code=code,
            defaults={
                "title": title,
                "funder": "Example Health Foundation",
                "study": study,
                "principal_investigator": u["research_lead"],
                "total_budget_usd": Decimal(120000),
                "compute_quota_usd": Decimal(15000),
                "compute_spend_usd": Decimal(4200),
                "start_date": today - timedelta(days=200),
                "end_date": today + timedelta(days=160),
                "status": status,
            },
        )
    for title, status in (
        ("ECG triage in silent mode: protocol", "preprint"),
        ("Synthetic ECG benchmark", "published"),
        ("Calibration under site shift", "under_review"),
        ("Subgroup audit framework", "draft"),
    ):
        Publication.objects.get_or_create(
            title=title,
            defaults={
                "authors": "Omondi V, Njoroge K, Akinyi L",
                "abstract": f"{title}.",
                "venue": "Multition Research Reports",
                "submission_status": status,
                "related_study": study,
                "is_public": status in {"preprint", "published"},
                "published_date": today - timedelta(days=30)
                if status == "published"
                else None,
            },
        )
    model = ModelVersion.objects.order_by("model_id").first()
    if (
        model
        and not ModelMonitoringSnapshot.objects.filter(
            model_version=model, notes__startswith="Demo"
        ).exists()
    ):
        for days, drift in ((14, "0.0400"), (7, "0.1100"), (1, "0.2600")):
            ModelMonitoringSnapshot.objects.create(
                model_version=model,
                recorded_at=now - timedelta(days=days),
                input_drift_score=Decimal(drift),
                eval_accuracy=Decimal("0.9100"),
                latency_p95_ms=180,
                request_count=1200,
                notes=f"Demo snapshot ({drift} drift)",
            )
    ctx.log("data access requests, applications, grants, publications, monitoring")

    # ------------------------------------------------------------------ partner portal
    org = (
        PartnerOrganization.objects.filter(
            name="Demo Clinical Validation Unit (Synthetic)"
        ).first()
        or PartnerOrganization.objects.order_by("name").first()
    )
    ctx.expect(
        org is not None, "No partner organisation: run seed_multition --demo first."
    )
    PartnerStudyAccess.objects.get_or_create(
        partner_user=u["partner"],
        study=study,
        defaults={"organization": org, "access_role": "validator"},
    )
    for summary, category, severity in (
        ("Sensitivity drops for paced rhythms", "clinical_safety", "blocker"),
        ("Consent form needs Swahili translation", "protocol_ethics", "advisory"),
        ("Alert wording is clear to ward nurses", "usability", "info"),
    ):
        PartnerReviewNote.objects.get_or_create(
            study=study,
            author=u["partner"],
            summary=summary,
            defaults={
                "organization": org,
                "model_version": model,
                "category": category,
                "severity": severity,
                "details": f"{summary}. Observed during the partner validation session.",
            },
        )

    packages = {p.code: p for p in ModelPackage.objects.all()}
    ecg = packages.get("PKG-CARDIO-ECG-01") or next(iter(packages.values()), None)
    ctx.expect(ecg is not None, "No model packages: run seed_multition --demo first.")
    deployments = []
    for code, name, status, model_kind in (
        ("CLI-DEMO-PILOT", "Coast General Hospital (pilot)", "active", "pilot_trial"),
        ("CLI-DEMO-SUSP", "Lakeside Diagnostics", "suspended", "rent_pay_per_call"),
        (
            "CLI-DEMO-REVIEW",
            "Highlands Cardiac Clinic",
            "pending_review",
            "rent_subscription",
        ),
    ):
        dep, created = ClientDeployment.objects.get_or_create(
            client_code=code,
            defaults={
                "organization_name": name,
                "partner_organization": org,
                "client_type": "hospital",
                "delivery_mode": "hybrid_edge",
                "commercial_model": model_kind,
                "status": status,
                "monthly_call_quota": 5000,
                "max_registered_devices": 4,
                "monthly_contract_value_usd": Decimal("400.00"),
                "contact_name": u["partner"].full_name,
                "contact_email": u["partner"].email,
                "country": "Kenya",
                "contract_start": today - timedelta(days=120),
                "contract_end": today + timedelta(days=245),
                "created_by": u["superadmin"],
            },
        )
        if created:
            dep.licensed_packages.add(ecg)
        deployments.append((dep, created))
    pilot = deployments[0][0]
    if deployments[0][1]:
        DeploymentApiKey.issue_key(
            deployment=pilot,
            name="Ward gateway (live)",
            environment="live",
            created_by=u["superadmin"],
        )
        revoked, _ = DeploymentApiKey.issue_key(
            deployment=pilot,
            name="Old integration key",
            environment="live",
            created_by=u["superadmin"],
        )
        DeploymentApiKey.objects.filter(pk=revoked.pk).update(is_active=False)
        DeploymentApiKey.issue_key(
            deployment=pilot,
            name="Expired test key",
            environment="test",
            expires_days=-1,
            created_by=u["superadmin"],
        )
        lic = ModelLicenseCertificate(
            deployment=pilot,
            package=ecg,
            license_type="pilot_trial",
            max_seats_or_devices=4,
            offline_grace_days=7,
            expires_at=now + timedelta(days=90),
        )
        lic.sign_and_save()
        old = ModelLicenseCertificate(
            deployment=pilot,
            package=ecg,
            license_type="pilot_trial",
            max_seats_or_devices=2,
            offline_grace_days=7,
            expires_at=now + timedelta(days=30),
        )
        old.sign_and_save()
        ModelLicenseCertificate.objects.filter(pk=old.pk).update(
            revoked_at=now - timedelta(days=4),
            revocation_reason="Replaced by the four-device licence.",
        )
        for i, dev_status in enumerate(
            ("active", "offline", "quarantined", "decommissioned")
        ):
            RegisteredEdgeDevice.objects.create(
                device_id=f"DEV-DEMO-{i + 1:02d}",
                deployment=pilot,
                license_certificate=lic,
                device_name=f"Ward {i + 1} ECG gateway",
                device_category="hospital_edge_box",
                hardware_fingerprint=secrets.token_hex(16),
                status=dev_status,
                last_heartbeat_at=now - timedelta(hours=[1, 30, 6, 400][i]),
                firmware_version="2.4.1",
            )
        ecg_inputs = [
            {
                "heart_rate_bpm": 72,
                "rr_intervals_ms": [830, 840, 820, 835, 828, 832],
                "qtc_ms": 418,
                "st_deviation_mm": 0.0,
                "irregular_rhythm": False,
            },
            {
                "heart_rate_bpm": 124,
                "rr_intervals_ms": [460, 610, 430, 700, 520, 650],
                "qtc_ms": 482,
                "st_deviation_mm": 0.6,
                "irregular_rhythm": True,
            },
            {
                "heart_rate_bpm": 54,
                "rr_intervals_ms": [1110, 1105, 1120, 1098, 1115, 1108],
                "qtc_ms": 436,
                "st_deviation_mm": 1.4,
                "irregular_rhythm": False,
            },
        ]
        if not settings.CLINICAL_ANALYSIS_ENABLED:
            ecg_inputs = []  # the analysis is paused, so no job can complete
        for i, payload in enumerate(ecg_inputs):
            job = InferenceJob.objects.create(
                deployment=pilot,
                package=ecg,
                modality=ecg.modality,
                status="queued",
                external_study_ref=f"WARD-{i + 1:04d}",
                billable_units=1,
            )
            execute_inference_job(job, payload)
        InferenceJob.objects.create(
            deployment=pilot,
            package=ecg,
            modality=ecg.modality,
            status="queued",
            external_study_ref="WARD-0004",
        )
        InferenceJob.objects.create(
            deployment=pilot,
            package=ecg,
            modality=ecg.modality,
            status="failed",
            external_study_ref="WARD-0005",
            error_message="Signal shorter than the 10 s minimum.",
        )
        ctx.expect(
            InferenceJob.objects.filter(deployment=pilot, status="completed").count()
            == len(ecg_inputs),
            "Pilot inference jobs did not complete",
        )
        reviewed = InferenceJob.objects.filter(
            deployment=pilot, status="completed"
        ).first()
        if reviewed:
            InferenceJob.objects.filter(pk=reviewed.pk).update(
                clinician_disposition="modified",
                reviewed_by_label="Dr. H. Mohamed",
                reviewed_at=now,
                clinician_notes="Agreed with rhythm; adjusted QT comment.",
            )
        # Invoices: two months back paid, last month overdue, an old voided draft, this month issued.
        for months_back, final in (
            (3, "void"),
            (2, "paid"),
            (1, "overdue"),
            (0, "issued"),
        ):
            ref = today.replace(day=1)
            for _ in range(months_back):
                ref = (ref - timedelta(days=1)).replace(day=1)
            start, end = resolve_billing_period(ref.year, ref.month)
            inv = generate_deployment_invoice(
                pilot,
                period_start=start,
                period_end=end,
                currency="USD",
                tax_rate_pct=Decimal(16),
                notes="Pilot subscription",
                enforce_sale_status=False,
                open_month_sample=months_back == 0,
            )
            if final == "paid":
                mark_invoice_paid(
                    inv,
                    payment_reference=f"BANK-{inv.invoice_number}",
                    payment_method="bank_transfer",
                )
            elif final in {"overdue", "void"}:
                inv.status = final
                inv.receipt_sha256 = inv.compute_receipt_hash()
                inv.save(update_fields=["status", "receipt_sha256"])
    ctx.log(
        "partner access, review notes, deployments, keys, licences, devices, jobs, invoices"
    )

    ctx.record(
        "Research",
        "9 paper submissions (every status), 5 data access requests, 4 fellowship applicants, grants, publications, drift alert",
    )
    ctx.record(
        "Partner / deployments",
        f"partner {u['partner'].email}: 3 deployments, 3 API keys, 2 licences, 4 devices, 5 jobs, "
        f"{DeploymentInvoice.objects.filter(deployment=pilot).count()} invoices",
    )

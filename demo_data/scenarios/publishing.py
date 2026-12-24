"""
Academic publishing: manuscripts in every editorial state, driven through the real portal views.

Covers draft, compliance correction, editorial assessment, peer review (invited, accepted,
declined, completed), minor and major revision, revised resubmission, desk reject, reject with an
appeal, withdrawal, production with proof pending, proof corrections, waived proof, published
articles across journals, a published correction, a retraction, an integrity case, and APC
invoices that are unpaid, paid, waived and refunded.
"""

from __future__ import annotations

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from demo_data.runner import docx_file, plain_docx

ABSTRACT = (
    "Background: Clinical AI tools are often validated on data from high-income settings. "
    "Methods: We evaluated the model on a retrospective cohort from three Kenyan referral hospitals, "
    "with patient-level splits, calibration analysis and subgroup audits by sex, age band and site. "
    "Results: Discrimination held across sites, while calibration drifted at the smallest site and was "
    "corrected with temperature scaling. Conclusions: Local validation changed deployment thresholds and "
    "should precede any clinical use."
)


def seed(ctx):
    from publishing.models import (
        EditorialDecisionRecord,
        Journal,
        Manuscript,
        PeerReview,
        PublicationRecord,
        PublishingFeeInvoice,
    )
    from publishing.services.template_generator import build_author_template_docx_bytes

    journals = (
        list(Journal.objects.filter(is_active=True).order_by("code"))
        if hasattr(Journal, "is_active")
        else list(Journal.objects.order_by("code"))
    )
    ctx.expect(journals, "No journals found: run seed_publishing first.")
    template_bytes = {
        j.pk: build_author_template_docx_bytes(j.active_author_template)
        for j in journals
        if j.active_author_template
    }
    journals = [j for j in journals if j.pk in template_bytes]
    main = next((j for j in journals if j.code == "MJCMAI"), journals[0])
    # The clinical sample papers stay in the health journals.
    other = [j for j in journals if j.pk != main.pk and j.division_id == main.division_id] or [main]
    by_code = {j.code: j for j in journals}

    def submit(
        author_key,
        title,
        journal=main,
        *,
        compliant=True,
        draft=False,
        article_type="Original Research",
        abstract=ABSTRACT,
        keywords="clinical AI, external validation, calibration, Kenya",
    ):
        client = ctx.as_user(author_key)
        author = ctx.user(author_key)
        content = (
            template_bytes[journal.pk]
            if compliant
            else plain_docx(title, [ABSTRACT, "Introduction", "Methods", "Results"])
        )
        payload = {
            "declarations_present": "1",
            "submission_mode": "draft" if draft else "submit",
            "journal": str(journal.pk),
            "article_type": article_type,
            "title": title,
            "abstract": abstract,
            "keywords": keywords,
            "co_authors_lines": (
                f"{author.full_name} | {author.publishing_profile.department or 'Medicine'} | "
                f"{author.publishing_profile.affiliation} | {author.publishing_profile.city or 'Nairobi'} | "
                f"{author.publishing_profile.country or 'Kenya'} | {author.email} |  | yes"
            ),
            "funding_declaration": "Supported by an institutional research grant.",
            "coi_declaration": "The authors declare no competing interests.",
            "ai_use_disclosure_type": Manuscript.AIDisclosureType.LANGUAGE_EDITING,
            "ai_use_disclosure_text": "A grammar assistant was used for language editing only.",
            "originality_confirmed": "on",
            "no_parallel_submission_confirmed": "on",
            "license_policy_confirmed": "on",
            "manuscript_file": docx_file("manuscript.docx", content),
            "anonymized_review_file": docx_file("manuscript_anonymised.docx", content),
        }
        client.post(reverse("publishing:submit_manuscript"), payload)
        ms = (
            Manuscript.objects.filter(title=title, submitting_author=author)
            .order_by("-created_at")
            .first()
        )
        ctx.expect(ms is not None, f'Manuscript "{title}" was not created')
        return ms

    def editor_post(ms, data, editor="editor"):
        ctx.as_user(editor).post(
            reverse(
                "publishing:editorial_manage",
                kwargs={"manuscript_number": ms.manuscript_number},
            ),
            data,
        )
        ms.refresh_from_db()
        return ms

    def assign(ms, reviewer_key, editor="editor"):
        editor_post(
            ms,
            {"action": "assign_reviewer", "reviewer": str(ctx.user(reviewer_key).pk)},
            editor,
        )
        review = (
            PeerReview.objects.filter(manuscript=ms, reviewer=ctx.user(reviewer_key))
            .order_by("-assigned_at" if hasattr(PeerReview, "assigned_at") else "-pk")
            .first()
        )
        ctx.expect(
            review is not None,
            f"Reviewer {reviewer_key} was not assigned to {ms.manuscript_number}",
        )
        return review

    def review_url(review):
        return reverse("publishing:reviewer_evaluate", kwargs={"review_id": review.pk})

    def accept_invite(review, reviewer_key):
        ctx.as_user(reviewer_key).post(
            review_url(review),
            {"action": "accept_invitation", "coi_confirmed_none": "on"},
        )

    def decline_invite(review, reviewer_key):
        ctx.as_user(reviewer_key).post(
            review_url(review),
            {
                "action": "decline_invitation",
                "declined_reason": "Travelling for the review period.",
            },
        )

    def submit_review(
        review,
        reviewer_key,
        recommendation,
        scores=(4, 4, 4, 4),
        comments="Clear methods; please expand the limitations section.",
    ):
        ctx.as_user(reviewer_key).post(
            review_url(review),
            {
                "recommendation": recommendation,
                "score_originality": scores[0],
                "score_methodology": scores[1],
                "score_clarity": scores[2],
                "score_significance": scores[3],
                "comments_to_author": comments,
                "confidential_comments_to_editor": "No concerns about research integrity.",
                "coi_confirmed_none": "on",
            },
        )
        review.refresh_from_db()
        ctx.expect(
            review.status == PeerReview.Status.COMPLETED,
            f"Review on {review.manuscript.manuscript_number} was not completed",
        )

    def decide(ms, decision, letter, editor="editor"):
        return editor_post(
            ms,
            {
                "action": "record_decision",
                "seen_status": Manuscript.objects.get(pk=ms.pk).status,
                "decision": decision,
                "decision_letter": letter,
                "internal_notes": "Recorded during demo seeding.",
            },
            editor,
        )

    def reviewed_and_decided(ms, decision, letter, recs=("accept", "minor_revision")):
        for reviewer_key, rec in zip(("reviewer", "reviewer2"), recs):
            review = assign(ms, reviewer_key)
            accept_invite(review, reviewer_key)
            submit_review(review, reviewer_key, rec)
        return decide(ms, decision, letter)

    prod = lambda ms: reverse(
        "publishing:production_manage",
        kwargs={"manuscript_number": ms.manuscript_number},
    )
    detail = lambda ms: reverse(
        "publishing:manuscript_detail",
        kwargs={"manuscript_number": ms.manuscript_number},
    )

    def preview(ms, volume="3", issue="1", pages="1-12", days_ago=0):
        client = ctx.as_user("publisher")
        client.get(prod(ms))
        pub = PublicationRecord.objects.get(manuscript=ms)
        client.post(
            prod(ms),
            {
                "action": "generate_preview",
                "brand_template": str(ms.journal.active_brand_template.pk),
                "article_number": pub.article_number,
                "volume": volume,
                "issue": issue,
                "page_range": pages,
                "publication_date": (
                    timezone.localdate() - timedelta(days=days_ago)
                ).isoformat(),
                "notice_type": PublicationRecord.NoticeType.NONE,
                "notice_text": "",
            },
        )
        return pub

    def publish(ms, **kwargs):
        pub = preview(ms, **kwargs)
        client = ctx.as_user("publisher")
        client.post(prod(ms), {"action": "reserve_doi"})
        client.post(prod(ms), {"action": "send_author_proof"})
        ctx.as_user(ms.submitting_author_key).post(
            detail(ms),
            {
                "action": "respond_author_proof",
                "proof_decision": "approve",
                "proof_notes": "Proof checked against the accepted version.",
            },
        )
        client = ctx.as_user("publisher")
        client.post(prod(ms), {"action": "approve_proof"})
        client.post(prod(ms), {"action": "publish_official"})
        pub.refresh_from_db()
        ctx.expect(pub.is_published, f"{ms.manuscript_number} did not publish")
        return pub

    def accepted(author_key, title, journal=main, **words):
        ms = submit(author_key, title, journal, **words)
        ms = reviewed_and_decided(
            ms,
            EditorialDecisionRecord.Decision.ACCEPT,
            "Accepted for publication after peer review.",
            recs=("accept", "accept"),
        )
        ctx.expect(
            ms.status == Manuscript.Status.ACCEPTED,
            f"{ms.manuscript_number} not accepted (status {ms.status})",
        )
        ms.submitting_author_key = author_key
        return ms

    # 1. Published articles across journals, issues and dates.
    published = []
    for i, (author_key, title, journal) in enumerate(
        [
            (
                "author",
                "External Validation of a Single-Lead ECG Arrhythmia Model in Three Kenyan Referral Hospitals",
                main,
            ),
            (
                "author2",
                "Calibration Drift of Cardiovascular Risk Scores Across West African Cohorts",
                main,
            ),
            (
                "author3",
                "Continuous Glucose Monitoring Variability as a Predictor of Hypoglycaemia in Type 1 Diabetes",
                other[0],
            ),
            (
                "author",
                "Patient-Level Data Splitting Prevents Leakage in Clinical Deep Learning Benchmarks",
                other[-1],
            ),
        ]
    ):
        ms = accepted(author_key, title, journal)
        published.append(
            publish(
                ms,
                volume="3",
                issue=str(1 + i // 2),
                pages=f"{1 + i * 14}-{12 + i * 14}",
                days_ago=60 - i * 15,
            )
        )
    for i, (author_key, title, code, keywords, subject) in enumerate(
        [
            ("author2", "Counting Maize Plants from Drone Pictures on Small Farms in Western Kenya", "MJSAFS",
             "drone pictures, maize, plant counts, Kenya",
             "counts maize plants in drone pictures of small farms and compares the counts with those made on foot"),
            ("author3", "Passenger Waiting Times on Minibus Routes: A Field Study in Nairobi", "MJITM",
             "minibuses, waiting time, public transport, Nairobi",
             "measures how long passengers wait at minibus stops at different hours of the day"),
            ("author", "Forecasting Hotel Arrivals on the Kenyan Coast from Bookings and Weather", "MJSTH",
             "hotels, forecasts, bookings, weather",
             "forecasts weekly hotel arrivals from early bookings and the weather of past seasons"),
        ]
    ):
        if code in by_code:
            abstract = (
                f"This sample article {subject}. We describe how the data was collected, the method, and the checks "
                "we made on data that was kept apart. We report where the method works well and where it fails, and we "
                "discuss what the results mean for people who plan and work in this field. The text is an example for "
                "a development copy of the site and does not report a real study."
            )
            ms = accepted(author_key, title, by_code[code], abstract=abstract, keywords=keywords)
            published.append(publish(ms, volume="1", issue="1", pages="1-12", days_ago=30 - i * 7))
    ctx.log(f"{len(published)} published articles")

    # A correction notice on one article and a retraction on another.
    client = ctx.as_user("publisher")
    for pub, notice, text in [
        (
            published[1],
            PublicationRecord.NoticeType.CORRECTION,
            "Correction: Table 2 footnote listed the wrong reference range; values are unchanged.",
        ),
        (
            published[3],
            PublicationRecord.NoticeType.RETRACTION,
            "Retracted at the authors' request after a coding error affected the primary analysis.",
        ),
    ]:
        client.post(
            prod(pub.manuscript),
            {
                "action": "save_metadata",
                "brand_template": str(pub.brand_template_id),
                "article_number": pub.article_number,
                "volume": pub.volume,
                "issue": pub.issue,
                "page_range": pub.page_range,
                "publication_date": pub.publication_date.isoformat(),
                "notice_type": notice,
                "notice_text": text,
            },
        )
    ctx.log("correction and retraction notices")

    # 2. Production: proof waiting for the author, author asked for corrections, proof waived.
    ms_proof = accepted(
        "author2",
        "Smartphone Photoplethysmography for Atrial Fibrillation Screening in Primary Care",
    )
    preview(ms_proof)
    ctx.as_user("publisher").post(prod(ms_proof), {"action": "send_author_proof"})

    ms_corr = accepted(
        "author3",
        "Fairness Audit of a Diabetic Retinopathy Classifier Across Camera Models",
    )
    preview(ms_corr)
    ctx.as_user("publisher").post(prod(ms_corr), {"action": "send_author_proof"})
    ctx.as_user("author3").post(
        detail(ms_corr),
        {
            "action": "respond_author_proof",
            "proof_decision": "request_corrections",
            "proof_notes": "Figure 3 legend swaps the sensitivity and specificity columns.",
        },
    )

    ms_waived = accepted(
        "author",
        "A Reporting Checklist for Clinical AI Studies in Low-Resource Settings",
    )
    preview(ms_waived)
    ctx.as_user("publisher").post(
        prod(ms_waived),
        {
            "action": "waive_author_proof",
            "proof_waiver_reason": "Corresponding author on extended field leave; co-author approved by email.",
        },
    )
    ctx.log("production queue (proof pending, corrections requested, waived)")

    # 3. Peer review in progress: invited, accepted, declined, one review in.
    ms_review = submit(
        "author",
        "Transfer Learning for Paediatric ECG Interpretation with Limited Labels",
    )
    r1 = assign(ms_review, "reviewer")
    accept_invite(r1, "reviewer")
    submit_review(r1, "reviewer", "major_revision", scores=(4, 3, 4, 4))
    r2 = assign(ms_review, "reviewer2")
    accept_invite(r2, "reviewer2")
    r3 = assign(ms_review, "reviewer3")
    decline_invite(r3, "reviewer3")

    ms_invited = submit(
        "author2", "Explainable Risk Prediction for Postpartum Haemorrhage"
    )
    assign(ms_invited, "reviewer")
    assign(ms_invited, "reviewer3")
    ctx.log("peer review (invited, accepted, declined, completed)")

    # 4. Revisions: minor waiting on the author, major resubmitted by the author.
    reviewed_and_decided(
        submit("author3", "Low-Cost Spirometry with a Smartphone Microphone"),
        EditorialDecisionRecord.Decision.MINOR_REVISION,
        "Please address the reviewers' minor comments.",
    )
    ms_major = reviewed_and_decided(
        submit(
            "author2",
            "Federated Learning for Sepsis Prediction Across County Hospitals",
        ),
        EditorialDecisionRecord.Decision.MAJOR_REVISION,
        "Substantial revision of the evaluation is needed.",
        recs=("major_revision", "major_revision"),
    )
    revised = template_bytes[main.pk]
    ctx.as_user("author2").post(
        detail(ms_major),
        {
            "action": "upload_revision",
            "manuscript_file": docx_file("revision.docx", revised),
            "anonymized_review_file": docx_file("revision_anonymised.docx", revised),
            "author_revision_notes": "Added site-held-out evaluation and a point-by-point response to reviewers.",
        },
    )
    ctx.log("revisions (minor pending, major resubmitted)")

    # 5. Editorial assessment, compliance correction, draft.
    submit("author3", "Ultrasound Image Quality Scoring for Antenatal Care")
    ms_noncompliant = submit(
        "author",
        "Wearable Blood Pressure Estimation Without Calibration",
        compliant=False,
    )
    submit(
        "author2",
        "Draft: Voice Biomarkers for Heart Failure Decompensation",
        draft=True,
    )
    ctx.log(f"assessment, compliance ({ms_noncompliant.get_status_display()}), draft")

    # 6. Desk reject, reject with an appeal, withdrawal, integrity case.
    ms_desk = submit("author3", "Blockchain Ledgers for Hospital Supply Chains")
    decide(
        ms_desk,
        EditorialDecisionRecord.Decision.DESK_REJECT,
        "Outside the scope of the journal.",
        "eic",
    )
    ms_rej = reviewed_and_decided(
        submit(
            "author", "Deep Learning Detection of Anaemia from Conjunctival Photographs"
        ),
        EditorialDecisionRecord.Decision.REJECT,
        "The reviewers identified a reference-standard problem.",
        recs=("reject", "major_revision"),
    )
    ctx.as_user("author").post(
        detail(ms_rej),
        {
            "action": "submit_appeal",
            "grounds": "Haemoglobin was measured by HemoCue in every participant; we can provide the laboratory audit.",
        },
    )
    ms_wd = submit("author2", "Automated Malaria Parasite Counting from Thin Smears")
    ctx.as_user("author2").post(
        detail(ms_wd),
        {
            "action": "withdraw_manuscript",
            "withdrawal_reason": "Adding a second validation site.",
        },
    )
    editor_post(
        ms_review,
        {
            "action": "create_allegation_case",
            "category": "image_concern",
            "summary": "A reviewer noted that two ECG strips in Figure 2 look identical.",
            "outcome_notes": "Raw tracings requested from the authors.",
        },
    )
    ctx.log("desk reject, reject with appeal, withdrawal, integrity case")

    # 7. APC invoices: unpaid, paid, waived, refunded.
    admin = ctx.as_user("superadmin")
    admin_url = reverse("publishing:admin_dashboard")
    for ms in (ms_proof, ms_corr, ms_waived, published[0].manuscript):
        if not PublishingFeeInvoice.objects.filter(manuscript=ms).exists():
            admin.post(
                admin_url,
                {
                    "action": "create_fee_invoice",
                    "manuscript": str(ms.pk),
                    "fee_type": "publication_apc",
                    "amount": "350.00",
                    "currency": "USD",
                },
            )
    invoices = {
        inv.manuscript_id: inv
        for inv in PublishingFeeInvoice.objects.filter(
            manuscript__in=[ms_proof, ms_corr, ms_waived, published[0].manuscript]
        )
    }
    ctx.expect(len(invoices) == 4, "APC invoices were not all created")
    for ms, key in ((ms_corr, "author3"), (published[0].manuscript, "author")):
        ctx.as_user(key).post(
            detail(ms), {"action": "pay_invoice", "invoice_id": invoices[ms.pk].pk}
        )
        ctx.as_user(key).post(
            detail(ms),
            {"action": "sandbox_settle_invoice", "invoice_id": invoices[ms.pk].pk},
        )
        invoices[ms.pk].refresh_from_db()
        ctx.expect(
            invoices[ms.pk].status == PublishingFeeInvoice.Status.PAID,
            f"APC invoice for {ms.manuscript_number} not paid",
        )
    admin = ctx.as_user("superadmin")
    admin.post(
        admin_url,
        {
            "action": "waive_fee_invoice",
            "invoice_id": invoices[ms_waived.pk].pk,
            "waiver_reason": "Research4Life group A country waiver.",
        },
    )
    admin.post(
        admin_url,
        {
            "action": "refund_fee_invoice",
            "invoice_id": invoices[published[0].manuscript_id].pk,
            "refund_reason": "Duplicate payment by the author's institution.",
        },
    )
    states = sorted(
        {
            inv.status
            for inv in PublishingFeeInvoice.objects.filter(
                pk__in=[i.pk for i in invoices.values()]
            )
        }
    )
    ctx.expect(
        states == ["paid", "refunded", "unpaid", "waived"],
        f"APC invoice states incomplete: {states}",
    )
    ctx.log(f"APC invoices: {', '.join(states)}")

    counts = {}
    for status in Manuscript.objects.filter(
        submitting_author__email__endswith="demo.multition.test"
    ).values_list("status", flat=True):
        counts[status] = counts.get(status, 0) + 1
    ctx.record(
        "Publishing",
        "manuscripts by status: "
        + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())),
    )

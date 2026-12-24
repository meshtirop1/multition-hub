"""Authoritative default CMS content for all 14 public pages of Multition Health Tech.

Seeded idempotently via Django migrations and `manage.py seed_multition` so every public page
and site-wide setting can be edited directly in Django Admin without overwriting admin edits.
"""

DEFAULT_SITE_SETTINGS = {
    'company_name': 'Multition Health Tech',
    'masthead_subtitle': 'Research, software and AI for health, farming and transport',
    'tagline': 'Evidence-led healthcare technology, built with responsible AI, strong engineering and collaboration.',
    'domain': 'multition.com',
    'location': 'Nairobi, Kenya',
    'contact_email': 'contact@multition.com',
    'privacy_email': 'privacy@multition.com',
    'legal_status_note': (
        'Planning & development build. Legal entity registration details, official leadership '
        'listings and regulatory statuses are updated as formally confirmed.'
    ),
    'announcement_banner': '',
}

DEFAULT_PAGES = [
    # 1. HOME
    {
        'slug': 'home',
        'nav_label': 'Home',
        'route_path': '/',
        'display_order': 10,
        'meta_title': 'Multition | Research, software and AI for health, farming and transport',
        'meta_description': (
            'Multition in Nairobi, Kenya publishes journals, trains interns, and researches and builds software '
            'and AI for health, farming and transport.'
        ),
        'eyebrow': '',
        'headline': 'Research, software and AI for health, farming and transport',
        'lead_paragraph': (
            'Multition publishes journals, trains interns, and researches and builds software and AI models.'
        ),
        'closing_heading': '',
        'closing_body': '',
        # website/home.py says where each path and the button lead.
        'sections': [
            {
                'section_key': 'paths',
                'group_name': 'home',
                'display_order': 10,
                'heading': 'What brings you here?',
                'body': '',
            },
            {
                'section_key': 'path-paper',
                'group_name': 'paths',
                'display_order': 20,
                'heading': 'I have a paper to publish',
                'body': 'Choose a journal, upload once, and follow every step to the decision.',
            },
            {
                'section_key': 'path-internship',
                'group_name': 'paths',
                'display_order': 30,
                'heading': 'I want an internship',
                'body': 'Real tasks, a named supervisor and a certificate anyone can verify.',
            },
            {
                'section_key': 'path-data',
                'group_name': 'paths',
                'display_order': 40,
                'heading': 'I need data labelled',
                'body': 'Tell us what you have and what you need marked, and we will talk it through.',
            },
            {
                'section_key': 'path-model',
                'group_name': 'paths',
                'display_order': 50,
                'heading': 'I want to rent a model',
                'body': 'See what each model studies and how far it has come.',
            },
            {
                'section_key': 'models',
                'group_name': 'home',
                'display_order': 60,
                'heading': 'Our models, where you need them',
                'body': 'We are preparing three ways to use our models. Models still in research are shown but not for sale.',
            },
            {
                'section_key': 'models-shared',
                'group_name': 'model_options',
                'display_order': 61,
                'heading': 'Shared',
                'body': 'Call it through our API. Many clients share the servers, which keeps the cost down.',
            },
            {
                'section_key': 'models-dedicated',
                'group_name': 'model_options',
                'display_order': 62,
                'heading': 'Dedicated',
                'body': 'Your own running copy, with reserved capacity.',
            },
            {
                'section_key': 'models-on-site',
                'group_name': 'model_options',
                'display_order': 63,
                'heading': 'On your server',
                'body': 'Runs inside your building, even offline, so your data stays with you.',
            },
            {
                'section_key': 'news',
                'group_name': 'home',
                'display_order': 90,
                'heading': 'News & Briefings',
                'body': 'Governance notes, methodology briefings, and institutional announcements from our research teams.',
            },
        ],
    },
    # 2. ABOUT / COMPANY
    {
        'slug': 'about',
        'nav_label': 'Company / About',
        'route_path': '/about/',
        'display_order': 20,
        'meta_title': 'About | Multition Health Tech',
        'meta_description': (
            'About Multition Health Tech: vision, mission, strategic clinical AI principles, and transparency governance.'
        ),
        'eyebrow': 'About Multition Health Tech',
        'headline': 'Building trustworthy healthcare AI from strong scientific and engineering foundations',
        'lead_paragraph': (
            'Multition Health Tech is envisioned as a product- and research-led healthcare technology company '
            'focused on proprietary software and AI tools for medical research, clinical workflows, and health data analysis.'
        ),
        'notice_title': 'Governance & Transparency Notice',
        'notice_body': (
            'In accordance with our commitment to publish only verified information, Multition Health Tech lists '
            'named leadership profiles, advisory board members, institutional partnerships, and regulatory approvals '
            'only after formal appointment, signed agreements, or official certification.'
        ),
        'sections': [
            {
                'section_key': 'vision',
                'group_name': 'core',
                'display_order': 10,
                'eyebrow': 'Vision',
                'heading': 'Healthcare improved by responsible technology',
                'body': (
                    'To contribute to a future in which responsible AI and digital technologies improve the '
                    'accessibility, quality and efficiency of healthcare.'
                ),
            },
            {
                'section_key': 'mission',
                'group_name': 'core',
                'display_order': 20,
                'eyebrow': 'Mission',
                'heading': 'Research, engineering & rigorous validation',
                'body': (
                    'To research, develop and responsibly deploy practical healthcare technologies through scientific '
                    'collaboration, engineering and rigorous validation.'
                ),
            },
            {
                'section_key': 'principles-intro',
                'group_name': 'intro',
                'display_order': 25,
                'eyebrow': 'Strategic Principles',
                'heading': 'How we make technical and clinical decisions',
                'body': '',
            },
            {
                'section_key': 'principle-evidence',
                'group_name': 'principles',
                'display_order': 30,
                'heading': 'Evidence before claims',
                'body': (
                    'We explicitly distinguish research concepts, prototypes, validated software, regulated medical devices, '
                    'and commercially deployed products.'
                ),
            },
            {
                'section_key': 'principle-safety',
                'group_name': 'principles',
                'display_order': 40,
                'heading': 'Patient safety first',
                'body': (
                    'Clinical decisions remain with qualified healthcare professionals unless a product holds the required '
                    'regulatory authorization and intended-use controls.'
                ),
            },
            {
                'section_key': 'principle-privacy',
                'group_name': 'principles',
                'display_order': 50,
                'heading': 'Privacy by design',
                'body': (
                    'We collect the minimum data necessary, separate company operations from sensitive research datasets, '
                    'and protect records throughout their lifecycle.'
                ),
            },
            {
                'section_key': 'principle-local',
                'group_name': 'principles',
                'display_order': 60,
                'heading': 'Local relevance, global quality',
                'body': (
                    'We build for African healthcare environments while applying internationally recognized software '
                    'engineering, security, and scientific evaluation standards.'
                ),
            },
            {
                'section_key': 'principle-ip',
                'group_name': 'principles',
                'display_order': 70,
                'heading': 'Intellectual property discipline',
                'body': (
                    'Code, models, dataset provenance, trademarks, and research outputs are formally documented and governed.'
                ),
            },
            {
                'section_key': 'principle-interop',
                'group_name': 'principles',
                'display_order': 80,
                'heading': 'Interoperability',
                'body': (
                    'We design versioned APIs and modular interfaces capable of integrating cleanly with approved '
                    'institutional healthcare systems.'
                ),
            },
        ],
    },
    # 3. TECHNOLOGIES / SOLUTIONS
    {
        'slug': 'technologies',
        'nav_label': 'Solutions & Products',
        'route_path': '/health/products/',
        'display_order': 30,
        'meta_title': 'Technologies & Products | Multition Health Tech',
        'meta_description': (
            'Proposed medical AI product family and formal maturity taxonomy of Multition Health Tech.'
        ),
        'eyebrow': 'Technologies & Product Portfolio',
        'headline': 'Proposed Medical AI Product Family',
        'lead_paragraph': (
            'Each proposed product follows a standard specification covering intended use, explicit exclusions, '
            'inputs/outputs, human oversight, evidence, known limitations, and regulatory status.'
        ),
        'notice_title': 'Important maturity disclosure:',
        'notice_body': (
            'All products listed below are currently at the **Concept / Research Direction** stage. None are '
            'clinically validated, approved as medical devices, or available for diagnostic use. Multition will '
            'prioritize one focused use case at a time based on data governance, clinical partnership, and measurable need.'
        ),
        'sections': [
            {
                'section_key': 'maturity-taxonomy',
                'group_name': 'taxonomy',
                'display_order': 10,
                'eyebrow': 'Maturity Taxonomy',
                'heading': 'How Multition labels product maturity',
                'body': (
                    '| Stage | Meaning | What May Be Claimed |\n'
                    '| --- | --- | --- |\n'
                    '| **Concept** | Problem and hypothesis defined; no working model required. | A proposed research direction only. |\n'
                    '| **Research Prototype** | A model or software workflow exists and is being tested internally. | Prototype or research-stage capability; not clinical performance. |\n'
                    '| **Internal Validation** | Testing on controlled datasets with documented methodology. | Results limited strictly to the tested data and protocol. |\n'
                    '| **External Validation** | Independent site or cohort used to assess generalizability. | Evidence from the specific validation study, with documented limitations. |\n'
                    '| **Controlled Pilot** | Supervised use with an approved institutional partner and governance. | Pilot status only; not broad clinical approval. |\n'
                    '| **Authorized Deployment** | Required regulatory and institutional authorizations are formally met. | Only the specific approved or permitted intended use. |'
                ),
            },
        ],
    },
    # 4. RESEARCH & INNOVATION
    {
        'slug': 'research',
        'nav_label': 'Research & Innovation',
        'route_path': '/research/',
        'display_order': 40,
        'meta_title': 'Research & Innovation | Multition Health Tech',
        'meta_description': (
            'Scientific rigor, reproducible ML pipelines, clinical evaluation standards, and public research registry.'
        ),
        'eyebrow': 'Research & Innovation',
        'headline': 'Scientific rigor, reproducible pipelines, and ethical data governance',
        'lead_paragraph': (
            'Every AI model at Multition Health Tech follows a structured 10-stage research lifecycle, from '
            'problem formulation and ethics approval through patient-level split evaluation, model cards, and drift monitoring.'
        ),
        'sections': [
            {
                'section_key': 'evaluation-standards',
                'group_name': 'standards',
                'display_order': 10,
                'heading': 'Evaluation Standards (Section 8.3)',
                'body': (
                    'We never rely on accuracy alone. Evaluation protocols are defined prior to model training and tailored to clinical context:\n\n'
                    '- **Classification:** Sensitivity, specificity, precision, recall, F1, ROC-AUC, PR-AUC, calibration curves, and confidence intervals.\n'
                    '- **Segmentation:** Dice similarity coefficient and intersection-over-union (IoU) alongside qualified clinical review.\n'
                    '- **Data Leakage Controls:** Strict patient-level or site-level splits with automated provenance tracking.\n'
                    '- **Fairness & Generalizability:** Subgroup analyses and external validation cohorts whenever feasible.'
                ),
            },
            {
                'section_key': 'model-documentation',
                'group_name': 'standards',
                'display_order': 20,
                'heading': 'Mandatory Model Documentation',
                'body': (
                    'Before any research model advances to internal or external validation, five governance artifacts are recorded in the Multition Research Platform:\n\n'
                    '- **Model Card:** Purpose, intended users, intended use, known limitations, and prohibited uses.\n'
                    '- **Dataset Statement:** Source, permissions, collection context, exclusions, and known biases.\n'
                    '- **Evaluation Report:** Study design, metrics, confidence intervals, and failure analysis.\n'
                    '- **Version History:** Git commit SHA, configuration, environment spec, and artifact SHA-256 checksum.\n'
                    '- **Deployment Record:** Access controls, monitoring plan, and tested rollback procedure.'
                ),
            },
            {
                'section_key': 'registry-header',
                'group_name': 'registry',
                'display_order': 30,
                'eyebrow': 'Public Research Registry',
                'heading': 'Approved public studies & publications',
                'body': 'Only studies and manuscripts explicitly cleared for public disclosure appear below.',
            },
            {
                'section_key': 'cardio',
                'group_name': 'clinical',
                'display_order': 40,
                'heading': 'Cardiovascular Signal Research (Figure 1)',
                'body': (
                    'Interactive synthetic Lead-II electrocardiogram and cardiac contraction model illustrating atrial '
                    'depolarization, ventricular systole, and R-R interval regularity. Select a rhythm preset below '
                    'or click the heart diagram to cycle rhythms.'
                ),
            },
            {
                'section_key': 'diabetes',
                'group_name': 'clinical',
                'display_order': 50,
                'heading': 'Diabetes & Cardiometabolic Health Focus',
                'body': (
                    'Diabetes mellitus is one of the fastest-growing chronic health conditions across Kenya, '
                    'sub-Saharan Africa, and globally. Through **Multition MetabolicAI** and **Multition CardioAI**, '
                    'we work with clinicians to study longitudinal glucose trajectories alongside cardiovascular signals.\n\n'
                    '- **Longitudinal glycemic & HbA1c patterns:** Studying post-meal spikes, overnight dips, and long-term HbA1c trajectories beyond single fasting snapshots.\n'
                    '- **The diabetes-cardiovascular link:** Chronic hyperglycemia shapes autonomic heart regulation and vascular health, making joint research essential.\n'
                    '- **Regional relevance & bias audits:** Requiring local subgroup parity reporting and institutional ethics approval before any clinical pilot.'
                ),
            },
            {
                'section_key': 'research_pathway',
                'group_name': 'clinical',
                'display_order': 60,
                'heading': 'Research Discipline & Eight-Gate Clinical Maturity Pathway',
                'body': (
                    'We draw a strict line between early concepts, internal prototypes, independent external validation, '
                    'controlled institutional pilots, and authorized clinical software.'
                ),
            },
            {
                'section_key': 'eight_gates',
                'group_name': 'clinical',
                'display_order': 65,
                'heading': 'Eight-Gate Clinical Maturity Pathway',
                'body': (
                    '1. Documented clinical need and physician interviews\n'
                    '2. Data access rights, IRB/ethics approvals, and quality audit\n'
                    '3. Baseline model and reproducible benchmark\n'
                    '4. Technical validation, subgroup bias, and calibration analysis\n'
                    '5. Clinical expert review and independent external validation\n'
                    '6. Security, privacy, usability, and regulatory assessment\n'
                    '7. Controlled institutional pilot with safety monitoring\n'
                    '8. Authorization, clinical release, and post-deployment surveillance'
                ),
            },
        ],
    },
    # 5. PARTNERSHIPS
    {
        'slug': 'partnerships',
        'nav_label': 'Partnerships',
        'route_path': '/partnerships/',
        'display_order': 50,
        'meta_title': 'Partnerships | Multition Health Tech',
        'meta_description': (
            'Partner with Multition Health Tech across hospitals, universities, medical laboratories, and health-tech platforms.'
        ),
        'eyebrow': 'Institutional Partnerships',
        'headline': 'Collaborating with clinical, academic, and healthcare leaders',
        'lead_paragraph': (
            'Responsible healthcare AI requires close collaboration between clinicians, biomedical researchers, '
            'data custodians, and software engineers. Explore how your institution can partner with Multition.'
        ),
        'notice_title': 'Expected response process:',
        'notice_body': (
            'Inquiries are logged and reviewed by our leadership and research leads. We aim to acknowledge '
            'institutional inquiries within 3 to 5 business days and schedule an introductory scoping call where aligned.'
        ),
        'closing_heading': 'Partnership Inquiry Form',
        'closing_body': 'Please do not submit patient-identifiable health information through this web form.',
        'sections': [
            {
                'section_key': 'pathway-hospitals',
                'group_name': 'pathways',
                'display_order': 10,
                'heading': 'Hospitals & Clinics',
                'body': (
                    'Unmet clinical need discovery, clinician workflow co-design, ethics-approved validation studies, '
                    'and controlled institutional pilots.'
                ),
            },
            {
                'section_key': 'pathway-universities',
                'group_name': 'pathways',
                'display_order': 20,
                'heading': 'Universities & Research Institutions',
                'body': (
                    'Joint research protocols, reproducible benchmark development, grant proposals, and peer-reviewed publications.'
                ),
            },
            {
                'section_key': 'pathway-labs',
                'group_name': 'pathways',
                'display_order': 30,
                'heading': 'Medical Laboratories & Public Health',
                'body': (
                    'Data quality workflows, specialized analytical tooling, and population-level research analytics under clear governance.'
                ),
            },
            {
                'section_key': 'pathway-tech',
                'group_name': 'pathways',
                'display_order': 40,
                'heading': 'Healthcare Technology Partners',
                'body': (
                    'Interoperable API integrations, infrastructure standards, and technical co-development once products meet validation gates.'
                ),
            },
        ],
    },
    # 6. CAREERS
    {
        'slug': 'careers',
        'nav_label': 'Careers',
        'route_path': '/careers/',
        'display_order': 60,
        'meta_title': 'Careers | Multition Health Tech',
        'meta_description': (
            'Open positions, research fellowships, and advisory opportunities at Multition Health Tech.'
        ),
        'eyebrow': 'Careers at Multition',
        'headline': 'Work on rigorous, meaningful healthcare technology',
        'lead_paragraph': (
            'We are building a multidisciplinary team combining software engineering, machine learning research, '
            'clinical oversight, and responsible governance.'
        ),
        'notice_title': 'Applicant Data Privacy Notice',
        'notice_body': (
            'Information submitted through our careers form is used strictly for recruitment evaluation and '
            'retained only for the duration necessary for hiring consideration, unless you consent to longer '
            'retention for future opportunities.'
        ),
        'closing_heading': 'Expression of Interest',
        'closing_body': 'Share your discipline, portfolio/CV link, and background.',
        'sections': [
            {
                'section_key': 'no-open-roles',
                'group_name': 'careers',
                'display_order': 10,
                'heading': 'Early-Stage Core Team & Advisory Network',
                'body': (
                    'We are currently establishing our early-stage core team and clinical advisory network. If you are a '
                    'software engineer, AI/ML researcher, clinical adviser, or privacy/regulatory specialist interested in '
                    'future roles, please submit an expression of interest.'
                ),
            },
        ],
    },
    # 7. NEWS & INSIGHTS
    {
        'slug': 'insights',
        'nav_label': 'News & Insights',
        'route_path': '/insights/',
        'display_order': 70,
        'meta_title': 'News & Insights | Multition Health Tech',
        'meta_description': 'Company announcements, governance notes, and research summaries from Multition Health Tech.',
        'eyebrow': 'News & Insights',
        'headline': 'Company announcements, governance notes, and research summaries',
        'lead_paragraph': 'Verified updates from Multition Health Tech with clear publication dates and editorial review.',
        'sections': [],
    },
    # 8. CONTACT
    {
        'slug': 'contact',
        'nav_label': 'Contact',
        'route_path': '/contact/',
        'display_order': 80,
        'meta_title': 'Contact | Multition Health Tech',
        'meta_description': 'Contact Multition Health Tech in Nairobi for clinical, research, partnership, or privacy inquiries.',
        'eyebrow': 'Contact Multition Health Tech',
        'headline': 'Start a conversation with our team',
        'lead_paragraph': (
            'Reach out regarding institutional partnerships, clinical or academic research collaborations, '
            'careers, data protection inquiries, or general questions.'
        ),
        'notice_title': 'Important clinical & privacy notice:',
        'notice_body': (
            'Do not send medical emergencies, personal diagnoses, or patient-identifiable health records through this '
            'website. {{COMPANY_NAME}} does not provide direct medical care or clinical advice through public web forms.'
        ),
        'closing_heading': 'Send an Inquiry',
        'closing_body': '',
        'sections': [
            {
                'section_key': 'channel-general',
                'group_name': 'channels',
                'display_order': 10,
                'heading': 'General & Institutional Inquiries',
                'body': '{{CONTACT_EMAIL}}\n\nLocation: {{LOCATION}}',
            },
            {
                'section_key': 'channel-privacy',
                'group_name': 'channels',
                'display_order': 20,
                'heading': 'Data Protection & Legal',
                'body': '{{PRIVACY_EMAIL}}\n\nFor privacy requests, security disclosures, or legal notices.',
            },
        ],
    },
    # 9. LEGAL: PRIVACY POLICY (KENYAN LAW, ALL 16 SECTIONS EDITABLE IN ADMIN)
    {
        'slug': 'legal-privacy',
        'nav_label': 'Privacy Policy (Kenyan Law)',
        'route_path': '/legal/privacy/',
        'display_order': 90,
        'meta_title': 'Privacy Policy & Data Protection Notice | Multition Health Tech',
        'meta_description': (
            'Comprehensive Privacy Policy and Data Protection Notice of Multition Health Tech prepared in accordance '
            'with the Constitution of Kenya, 2010, the Data Protection Act, No. 24 of 2019, and Kenyan health and cyber law.'
        ),
        'eyebrow': 'Legal & Data Protection · Republic of Kenya',
        'headline': 'Privacy Policy & Data Protection Notice',
        'document_version': '2.0',
        'effective_date': 'November 2026',
        'notice_title': 'Legal Governance & Pre-Commercial Disclosure:',
        'notice_body': (
            'This Privacy Policy is structured in accordance with the **Constitution of Kenya, 2010 (Article 31)**, '
            'the **Kenya Data Protection Act, No. 24 of 2019 (DPA 2019)**, the **Data Protection (General) Regulations, '
            '2021**, the **Health Act, No. 21 of 2017**, the **Digital Health Act, No. 15 of 2023**, and the '
            '**Computer Misuse and Cybercrimes Act, No. 5 of 2018**. In keeping with our commitment to transparent '
            'governance, prior to any commercial processing of live clinical patient records at scale, {{COMPANY_NAME}} '
            'obtains formal Advocate review, completes mandatory **Office of the Data Protection Commissioner (ODPC)** '
            'registration as a Data Controller and Data Processor under Legal Notice No. 265 of 2021, and executes '
            'binding institutional Data Processing Agreements (DPAs).'
        ),
        'sections': [
            {
                'section_key': 'pp-scope',
                'group_name': 'legal',
                'display_order': 10,
                'heading': '1. Scope, Identity of Data Controller & Kenyan Statutory Framework',
                'body': (
                    'This Privacy Policy explains how **{{COMPANY_NAME}}** ("Multition", "we", "us", or "our"), '
                    'operating from {{LOCATION}}, collects, uses, stores, protects, shares, and disposes of personal '
                    'data when you visit our public website (`{{DOMAIN}}`), submit an inquiry or fellowship application, '
                    'submit a research manuscript to our peer-review pipeline, access our Approved Papers Library, or '
                    'interact with our institutional Partner Validation Portal, API gateway, or billing services.\n\n'
                    'We uphold the fundamental right to privacy guaranteed under **Article 31(c) and (d) of the Constitution '
                    'of Kenya, 2010**, and align our data governance practices with the following Kenyan statutes and '
                    'subsidiary legislation:\n\n'
                    '- **Data Protection Act, No. 24 of 2019 (DPA 2019)** and its subsidiary regulations: the Data Protection (General) Regulations, 2021 (Legal Notice No. 263), the Data Protection (Complaints Handling Procedure and Enforcement) Regulations, 2021 (Legal Notice No. 264), and the Data Protection (Registration of Data Controllers and Data Processors) Regulations, 2021 (Legal Notice No. 265).\n'
                    '- **Health Act, No. 21 of 2017** (specifically Section 11 on confidentiality of patient health records and Section 104 on health information systems) and the **Digital Health Act, No. 15 of 2023** (governing digital health platforms, data stewardship, and interoperability under the Digital Health Agency).\n'
                    '- **Science, Technology and Innovation Act, 2013 (Cap. 511)** governing research licensing by the National Commission for Science, Technology and Innovation (**NACOSTI**) and ethical oversight by accredited Institutional Scientific and Ethics Review Committees (**ISERC / IRB**).\n'
                    '- **Computer Misuse and Cybercrimes Act, No. 5 of 2018 (CMCA 2018)** governing system integrity, security logging, protection against unauthorized interception or access, and cyber incident reporting.\n\n'
                    'Where {{COMPANY_NAME}} hosts or provides AI models to a hospital, clinic, laboratory, or digital health '
                    'application under an executed institutional agreement, the hospital or partner institution acts as the '
                    '**Data Controller** for its patients\' records and Multition acts strictly as a **Data Processor** '
                    '(or provides an offline On-Premise Edge Appliance where zero patient data leaves the hospital\'s local network).'
                ),
            },
            {
                'section_key': 'pp-definitions',
                'group_name': 'legal',
                'display_order': 20,
                'heading': '2. Key Statutory Definitions (DPA 2019)',
                'body': (
                    'Terms used in this notice carry the meanings assigned to them under Section 2 of the Kenya Data Protection Act, 2019:\n\n'
                    '- **Personal Data:** Any information relating to an identified or identifiable natural person ("Data Subject").\n'
                    '- **Sensitive Personal Data:** Data revealing a natural person\'s race, health status, ethnic social origin, conscience, belief, genetic data, biometric data, property details, marital status, family details, sex, or sexual orientation.\n'
                    '- **Health Data:** Data related to the state of physical or mental health of the data subject, including records regarding the past, present, or future state of health, clinical tests, biosignals (such as ECG strips), medical images, or glycemic trajectories.\n'
                    '- **Data Controller & Data Processor:** A Data Controller determines the purpose and means of processing personal data; a Data Processor processes personal data on behalf of the Data Controller under written instructions.\n'
                    '- **De-identification / Anonymization:** The irreversible removal of direct and indirect identifiers so that a natural person can no longer be identified, directly or indirectly, by any means reasonably likely to be used.'
                ),
            },
            {
                'section_key': 'pp-categories',
                'group_name': 'legal',
                'display_order': 30,
                'heading': '3. Categories of Personal Data We Collect Across Platform Surfaces',
                'body': (
                    'Consistent with **Section 25(d) of the DPA 2019 (Data Minimisation)**, we collect only the minimum '
                    'personal data adequate, relevant, and limited to what is necessary for each specific interaction:\n\n'
                    '| Platform Surface | Categories of Data Collected | Source of Data |\n'
                    '| --- | --- | --- |\n'
                    '| **Public Website & Inquiry Forms** (Contact, Partnerships, Careers) | Full name, business/personal email address, organization name, job title/role, inquiry category, message content, explicit consent timestamp, and anti-spam metadata. | Directly from you when submitting a form (Section 28 DPA 2019). |\n'
                    '| **Research Calls & Manuscript Submissions** (Modules M11 to M14) | Author and applicant names, institutional affiliations, ORCID iDs, CVs/qualifications, manuscript abstracts, conflict-of-interest declarations, ethics clearance references, and peer-review communications. | Directly from submitting authors, fellowship applicants, and assigned peer reviewers. |\n'
                    '| **Publication Fee & Institutional Billing** (Paystack) | Payer email address, organization billing details, invoice reference numbers, payment status, USD/KES amounts, and transaction references. **We do not collect, process, or store raw payment card numbers (PAN), CVV codes, or mobile money PINs**; these are handled exclusively by PCI-DSS certified Paystack. | Directly from you and payment confirmation webhooks from Paystack. |\n'
                    '| **Institutional Partner Portal, API Clients & Staff Workspace** | Account credentials (salted password hashes), role-based access control (RBAC) assignments, multi-factor authentication (MFA) metadata, API key prefixes/hashes, audit logs, and IP/User-Agent security telemetry. | Generated during authorized account provisioning and authenticated sessions. |\n'
                    '| **On-Premise Hospital & OEM Edge Appliances** | Zero-PHI operational telemetry only: hardware fingerprint hash, signed license verification status, model package version, daily inference volume count, and anonymized latency metrics. **No patient names, IDs, scans, ECGs, or clinical outputs are transmitted to Multition.** | Automated operational metering from authorized Edge Appliance installations. |'
                ),
            },
            {
                'section_key': 'pp-health',
                'group_name': 'legal',
                'display_order': 40,
                'heading': '4. Strict Prohibition on Public PHI & Governance of Sensitive Health Data (Section 46)',
                'body': (
                    '**Do Not Submit Patient Data Through Public Web Forms:** Our public contact, partnership, career, '
                    'and manuscript inquiry forms are strictly prohibited from receiving Patient-Identifiable Health Information (PHI), '
                    'medical diagnoses, national ID numbers, or clinical records of individuals. If PHI is submitted inadvertently '
                    'through a public form, we quarantine and securely erase it upon discovery and notify the sender.\n\n'
                    '**Statutory Safeguards for Clinical Research & Institutional Pilots (Section 46 DPA 2019):** '
                    'Under Section 46 of the Kenya Data Protection Act, 2019, personal data relating to health may only be processed:\n\n'
                    '1. By or under the responsibility of a licensed healthcare provider, or by a person subject to an enforceable obligation of professional secrecy under Kenyan law;\n'
                    '2. Under an approved **Institutional Scientific and Ethics Review Committee (ISERC / IRB)** protocol and applicable **NACOSTI** research permit for biomedical research;\n'
                    '3. Following completion of a mandatory **Data Protection Impact Assessment (DPIA)** under **Section 31 of the DPA 2019**; and\n'
                    '4. Within technically isolated, access-controlled environments using de-identified datasets (strictly stripped of Kenyan National IDs, hospital MRNs, names, phone numbers, and exact dates of birth) governed by a signed Memorandum of Understanding (MOU) and Data Use Agreement (DUA).'
                ),
            },
            {
                'section_key': 'pp-lawful-basis',
                'group_name': 'legal',
                'display_order': 50,
                'heading': '5. Purposes & Lawful Bases for Processing (Section 30 & Section 32)',
                'body': (
                    'We adhere strictly to all eight data protection principles in **Section 25 of the DPA 2019** and '
                    'process personal data only where a valid lawful basis exists under **Section 30(1)**:\n\n'
                    '- **Express Consent (Section 30(1)(a) & Section 32):** When you check the explicit consent box on our Contact, Partnerships, Careers, or Research Submission forms. You have the right to withdraw consent at any time by emailing {{PRIVACY_EMAIL}}, without affecting the lawfulness of prior processing.\n'
                    '- **Performance of a Contract (Section 30(1)(b)(i)):** To administer executed hospital pilot MOUs, API rental or model licensing contracts, institutional invoicing, manuscript publication workflows, and staff or fellowship agreements.\n'
                    '- **Compliance with Legal Obligations (Section 30(1)(b)(ii)):** To satisfy Kenyan statutory obligations under tax law (Kenya Revenue Authority invoicing records), the DPA 2019, the Health Act 2017, the Digital Health Act 2023, and cybercrime incident reporting under CMCA 2018.\n'
                    '- **Legitimate Interests (Section 30(1)(b)(vii)):** To protect our network, detect intrusion attempts, enforce rate limits and honeypot spam controls, and maintain immutable security audit logs, provided such interests are not overridden by your fundamental rights and freedoms.\n'
                    '- **Historical, Statistical, or Scientific Research (Section 30(1)(b)(viii)):** Strictly under institutional ethics approval, de-identification, and appropriate safeguards preventing identification of data subjects in published outputs.'
                ),
            },
            {
                'section_key': 'pp-automated',
                'group_name': 'legal',
                'display_order': 60,
                'heading': '6. Automated Processing, AI Inference & Human Oversight (Section 35)',
                'body': (
                    'Under **Section 35(1) of the Kenya Data Protection Act, 2019**, every data subject has the right '
                    'not to be subject to a decision based solely on automated processing, including profiling, which produces legal '
                    'effects concerning or significantly affecting them.\n\n'
                    '- **No Automated Decisions on Public Website Visitors:** Multition does not perform automated profiling, credit scoring, or automated rejection of website inquiries or job applicants. All inquiries and applications are reviewed by authorized human personnel.\n'
                    '- **Human-in-the-Loop Clinical AI Principle:** All Multition CardioAI, MetabolicAI, VisionAI, and GenoAI modules are designed strictly as clinician-assistive research and decision-support tools. Even after future regulatory authorization, outputs are structured with confidence bounds and disclaimers so that qualified, licensed healthcare professionals retain final diagnostic and therapeutic authority.\n'
                    '- **Synthetic Interactive Figures:** The beating heart / Lead-II ECG strip and 24-hour glucose explorer on our homepage execute purely synthetic, client-side educational curves in your browser and transmit zero personal or health data to our servers.'
                ),
            },
            {
                'section_key': 'pp-children',
                'group_name': 'legal',
                'display_order': 70,
                'heading': '7. Personal Data Relating to Children (Section 33)',
                'body': (
                    'In accordance with **Section 33 of the DPA 2019** and the **Children Act, No. 29 of 2022**, '
                    'Multition does not knowingly collect or process personal data of persons under the age of **18 years** '
                    'through our public website. Our public services are intended for adult healthcare professionals, researchers, '
                    'institutional representatives, and technology partners. If we learn that personal data of a child has been '
                    'submitted without verifiable parental or guardian consent, we will promptly delete it. Any future pediatric '
                    'clinical research will require dedicated ISERC/IRB pediatric ethics approval and verified parental or guardian '
                    'consent plus age-appropriate assent.'
                ),
            },
            {
                'section_key': 'pp-cookies',
                'group_name': 'legal',
                'display_order': 80,
                'heading': '8. Cookies, Sessions & Technical Telemetry',
                'body': (
                    'We practice minimal, privacy-respecting web engineering. We do **not** deploy third-party '
                    'advertising cookies, behavioral tracking pixels, social-media retargeting scripts, or cross-site profiling.\n\n'
                    '- **Strictly Necessary Security & Session Cookies:** `csrftoken` (protects web forms against Cross-Site Request Forgery) and `sessionid` (maintains authenticated sessions for Staff Workspace and Partner Portal users, configured with `HttpOnly`, `SameSite=Lax`, and `Secure` attributes in production).\n'
                    '- **Server Access & Request ID Logs:** Standard HTTP request metadata (timestamp, URL path, HTTP status, unique `X-Request-ID`, and IP address) retained solely for availability monitoring, abuse rate-limiting, and security incident investigation.'
                ),
            },
            {
                'section_key': 'pp-sharing',
                'group_name': 'legal',
                'display_order': 90,
                'heading': '9. Third-Party Processors, Payment Gateways & Disclosures',
                'body': (
                    '**We never sell, rent, or trade personal data to third parties or data brokers.** We disclose '
                    'personal data strictly on a need-to-know basis to vetted categories of recipients bound by written '
                    'confidentiality and Data Processing Agreements (Section 42 DPA 2019):\n\n'
                    '- **Payment Processing:** Paystack (for optional manuscript publication fees and institutional deployment invoice settlement), verified via HMAC-SHA512 webhook signatures.\n'
                    '- **Cloud Infrastructure & Transactional Email:** Hardened hosting, encrypted database backup, and SMTP delivery providers operating under strict access controls and TLS encryption.\n'
                    '- **Independent Peer Reviewers & Ethics Bodies:** Manuscript metadata and anonymized review files shared with assigned reviewers under double-blind confidentiality agreements, or audit records shared with accredited ISERC/IRB boards or NACOSTI when required for research oversight.\n'
                    '- **Kenyan Regulators & Lawful Compulsion:** The Office of the Data Protection Commissioner (ODPC), the Pharmacy and Poisons Board (PPB), the Digital Health Agency, the Kenya Revenue Authority (KRA), or Kenyan courts where disclosure is strictly compelled by law or court order.'
                ),
            },
            {
                'section_key': 'pp-crossborder',
                'group_name': 'legal',
                'display_order': 100,
                'heading': '10. Cross-Border Transfers & Data Localization Safeguards (Sections 48 to 50)',
                'body': (
                    'Where personal data must be transferred outside the Republic of Kenya (for example, to cloud hosting, '
                    'email delivery, or international academic indexing services such as DOI/ORCID registries), {{COMPANY_NAME}} '
                    'strictly complies with **Sections 48 and 49 of the DPA 2019** and **Part VII of the Data '
                    'Protection (General) Regulations, 2021** by ensuring one or more of the following safeguards prior to transfer:\n\n'
                    '1. Proof of appropriate data protection safeguards in the recipient jurisdiction (including binding Standard Contractual Clauses and end-to-end encryption) documented and verifiable by the ODPC;\n'
                    '2. Transfers only to jurisdictions recognized as having commensurate data protection laws; or\n'
                    '3. Explicit, informed consent of the data subject after being notified of potential transfer risks where required for sensitive personal data under Section 49(1).\n\n'
                    'For Kenyan hospital deployments processing sensitive clinical data, our **Multition Edge Appliance** '
                    'architecture enables **100% local on-premise execution** within the hospital\'s own LAN so clinical '
                    'data never leaves Kenya or even the hospital facility, supporting strict compliance with Kenyan health data '
                    'sovereignty expectations under the Digital Health Act, 2023 and Regulation 26 of the General Regulations, 2021.'
                ),
            },
            {
                'section_key': 'pp-retention',
                'group_name': 'legal',
                'display_order': 110,
                'heading': '11. Data Retention & Disposal Schedule',
                'body': (
                    'In compliance with **Section 39 of the DPA 2019**, personal data is kept no longer than necessary '
                    'for the purpose for which it was collected, after which it is securely erased, cryptographically purged, or '
                    'irreversibly anonymized:\n\n'
                    '| Data Category | Retention Period | Statutory / Operational Basis |\n'
                    '| --- | --- | --- |\n'
                    '| General, Contact & Partnership Inquiries | Up to 24 months from last correspondence (or earlier upon erasure request) | Inquiry resolution and institutional relationship continuity. |\n'
                    '| Career & Research Fellowship Applications | 12 months after recruitment cycle closes (unless hired or renewed consent given) | Recruitment evaluation and equal-opportunity record keeping. |\n'
                    '| Published Approved Papers & Author Attribution | Permanent scholarly archive (DOI, author names, affiliations, SPDX license) | Scientific record integrity and open-access academic citation. |\n'
                    '| Billing Invoices & Financial Transaction Records | 7 years from the end of the financial year | Statutory tax and accounting retention under Kenyan law (Tax Procedures Act, 2015). |\n'
                    '| Security Audit Logs, API Access & Incident Records | 12 to 36 months (immutable append-only audit trail) | System security, forensic recovery, and CMCA 2018 / DPA 2019 accountability. |\n'
                    '| De-identified Research Datasets (Governed Pilots) | Strictly per ISERC/IRB protocol and institutional DUA retention window | Reproducibility audit and signed Data Use Agreement terms. |'
                ),
            },
            {
                'section_key': 'pp-security',
                'group_name': 'legal',
                'display_order': 120,
                'heading': '12. Technical & Organizational Security Controls (Section 41 & CMCA 2018)',
                'body': (
                    'Pursuant to **Section 41 of the DPA 2019 (Data Protection by Design and by Default)**, Multition '
                    'implements layered technical and organizational controls across our platform:\n\n'
                    '- **Encryption in Transit & at Rest:** Strict HTTPS/TLS 1.2+ with HSTS across all public and API endpoints, plus encrypted database and backup storage.\n'
                    '- **Access Control & Least Privilege:** Fine-grained Role-Based Access Control (RBAC) across Staff Workspace and Partner Portal, strong password hashing (PBKDF2/Argon2), optional MFA, and zero public exposure of internal OpenAPI documentation.\n'
                    '- **API & Edge Cryptography:** SHA-256 hashed bearer API keys, Ed25519-signed license envelopes for offline Edge Appliances, SHA-256 verification of ONNX model weights, and HMAC-SHA256 signed webhooks.\n'
                    '- **Continuous Security Operations:** Automated vulnerability tracking, security incident response playbooks, append-only audit logging, and tested backup/recovery drills.'
                ),
            },
            {
                'section_key': 'pp-breach',
                'group_name': 'legal',
                'display_order': 130,
                'heading': '13. Personal Data Breach Notification Protocol (Section 43)',
                'body': (
                    'In the event of a personal data breach that compromises the confidentiality, integrity, or availability of '
                    'personal data held by {{COMPANY_NAME}}, we follow the statutory procedure under **Section 43 of the '
                    'DPA 2019** and Regulation 38 of the General Regulations, 2021:\n\n'
                    '1. **Immediate Containment & Forensic Triage:** Isolate affected systems, revoke compromised keys/sessions, and preserve forensic audit logs.\n'
                    '2. **72-Hour ODPC Notification:** Notify the **Office of the Data Protection Commissioner (ODPC)** without delay and, where feasible, **within seventy-two (72) hours** of becoming aware of a notifiable breach, detailing the nature of the breach, affected categories, likely consequences, and remedial measures taken.\n'
                    '3. **Communication to Affected Data Subjects & Controllers:** Where the breach poses a real risk of harm to affected individuals, communicate the breach to them in writing without undue delay (and notify institutional hospital Data Controllers immediately under the applicable DPA), together with practical steps they can take to protect themselves.\n'
                    '4. **National KE-CIRT/CC Reporting:** Where a breach involves a critical cybercrime incident under the Computer Misuse and Cybercrimes Act, 2018, file statutory incident notifications with the National Kenya Computer Incident Response Team (National KE-CIRT/CC).'
                ),
            },
            {
                'section_key': 'pp-rights',
                'group_name': 'legal',
                'display_order': 140,
                'heading': '14. Your Statutory Data Subject Rights & Response Timelines (Section 26)',
                'body': (
                    'Under **Section 26 of the Kenya Data Protection Act, 2019** and Part II of the Data Protection '
                    '(General) Regulations, 2021, you have the following enforceable rights regarding your personal data:\n\n'
                    '- **Right to be Informed (Section 26(a) & Section 29):** To know what personal data is collected, the purpose, lawful basis, recipients, and retention period before collection.\n'
                    '- **Right of Access (Section 26(b)):** To request confirmation of whether we process your personal data and receive a copy free of charge (responded to within **7 days** under Regulation 9(3) of the General Regulations, 2021, subject to identity verification).\n'
                    '- **Right to Object (Section 26(c)):** To object at any time to the processing of all or part of your personal data on grounds relating to your particular situation, or to direct marketing (responded to within **14 days** under Regulation 8).\n'
                    '- **Right to Rectification (Section 26(d)):** To request correction of false, inaccurate, outdated, or misleading personal data (responded to within **14 days** under Regulation 10).\n'
                    '- **Right to Erasure / Deletion (Section 26(e)):** To request deletion of personal data that is no longer necessary, was unlawfully processed, or where consent is withdrawn, subject to statutory retention obligations (responded to within **14 days** under Regulation 12).\n'
                    '- **Right to Data Portability (Section 38):** To receive personal data you provided to us in a structured, commonly used, machine-readable format (such as JSON or CSV) and transmit it to another controller (responded to within **30 days** under Regulation 11).\n'
                    '- **Right Regarding Automated Decision-Making (Section 35):** To request human review and contest any decision based solely on automated processing.\n'
                    '- **Right to Withdraw Consent (Section 32(2)):** To withdraw previously granted consent at any time.\n\n'
                    '**How to Exercise Your Rights:** Send a written request to our Data Protection Desk at '
                    '{{PRIVACY_EMAIL}} specifying the right you wish to exercise and sufficient details for us to reasonably '
                    'verify your identity and locate your records. We do not charge a fee for standard data subject requests '
                    'unless a request is manifestly unfounded or excessive under Kenyan law.'
                ),
            },
            {
                'section_key': 'pp-odpc',
                'group_name': 'legal',
                'display_order': 150,
                'heading': '15. Right to Lodge a Complaint with the ODPC (Section 56)',
                'body': (
                    'If you believe that {{COMPANY_NAME}} has infringed your rights under the Kenya Data Protection Act, 2019 '
                    'or you are dissatisfied with our response to a privacy request, we encourage you to contact us first at '
                    '{{PRIVACY_EMAIL}} so we can resolve the matter promptly. You also have the statutory right under '
                    '**Section 56 of the DPA 2019** to lodge a formal complaint directly with Kenya\'s supervisory authority:\n\n'
                    '**Office of the Data Protection Commissioner (ODPC)**\n'
                    'Britam Tower, Hospital Road, Upper Hill, P.O. Box 30920-00100, Nairobi, Kenya\n'
                    'Website: https://www.odpc.go.ke | Email: info@odpc.go.ke / complaint@odpc.go.ke'
                ),
            },
            {
                'section_key': 'pp-updates',
                'group_name': 'legal',
                'display_order': 160,
                'heading': '16. Amendments & Data Protection Contact',
                'body': (
                    'We may update this Privacy Policy periodically to reflect changes in Kenyan law, ODPC guidance, Digital Health '
                    'Agency regulations, or our platform architecture. Material changes will be reflected by an updated version '
                    'number and effective date at the top of this page.\n\n'
                    '**Data Protection & Legal Compliance Desk:** {{COMPANY_NAME}}, {{LOCATION}}\n'
                    'Privacy & Data Subject Requests: {{PRIVACY_EMAIL}}\n'
                    'General & Institutional Inquiries: {{CONTACT_EMAIL}}'
                ),
            },
        ],
    },
    # 10. LEGAL: TERMS OF USE (KENYAN LAW, ALL 16 SECTIONS EDITABLE IN ADMIN)
    {
        'slug': 'legal-terms',
        'nav_label': 'Terms of Use (Kenyan Law)',
        'route_path': '/legal/terms/',
        'display_order': 100,
        'meta_title': 'Terms of Use & Platform Conditions | Multition Health Tech',
        'meta_description': (
            'Comprehensive Terms of Use and Platform Conditions of Multition Health Tech governed by the Laws of the '
            'Republic of Kenya, including electronic contract law, medical device disclaimers, IP rights, acceptable use '
            'under CMCA 2018, and Nairobi dispute resolution.'
        ),
        'eyebrow': 'Legal & Platform Governance · Republic of Kenya',
        'headline': 'Website & Platform Terms of Use',
        'document_version': '2.0',
        'effective_date': 'November 2026',
        'notice_title': 'Important Clinical, Regulatory & Pre-Commercial Notice:',
        'notice_body': (
            'Nothing on this website constitutes medical advice, clinical diagnosis, treatment guidance, or a representation '
            'of regulatory approval as a medical device under the **Pharmacy and Poisons Act (Cap. 244, Laws of Kenya)** '
            'or any international regulatory regime. All Multition AI product specifications (CardioAI, MetabolicAI, '
            'VisionAI, and GenoAI) are currently at the **Concept / Research Direction** stage unless formally updated '
            'with verified regulatory certification. Prior to commercial hospital or diagnostic deployment, these Terms '
            'are supplemented by Advocate-reviewed Master Services Agreements (MSAs), Data Processing Agreements (DPAs), '
            'and Institutional Pilot MOUs.'
        ),
        'sections': [
            {
                'section_key': 't-acceptance',
                'group_name': 'legal',
                'display_order': 10,
                'heading': '1. Acceptance of Terms & Electronic Contracting (Cap. 23 & KICA Cap. 411A)',
                'body': (
                    'These Terms of Use ("Terms") constitute a legally binding agreement under the **Law of Contract Act '
                    '(Cap. 23, Laws of Kenya)** between you (whether acting as an individual visitor, researcher, clinician, '
                    'or duly authorized representative of a hospital, university, laboratory, or corporate entity) and '
                    '**{{COMPANY_NAME}}** ("Multition", "we", "us", or "our"), operating in {{LOCATION}}.\n\n'
                    'By accessing or browsing `{{DOMAIN}}`, submitting a form or manuscript, downloading open-access '
                    'citations, or logging into an authorized Multition portal, you agree to be bound by these Terms and our '
                    'Privacy Policy & Data Protection Notice. Pursuant to **Sections 83G through 83P of the Kenya Information '
                    'and Communications Act (Cap. 411A, KICA)**, electronic records, click-through consent checkboxes, '
                    'audit-logged form submissions, and digital API acknowledgements carry full legal validity and '
                    'enforceability as written instruments under Kenyan law.\n\n'
                    'You confirm that you are at least **18 years of age** (the age of legal majority in Kenya) and '
                    'possess full legal capacity to enter into these Terms. If you accept on behalf of a hospital, university, '
                    'or company, you warrant that you hold proper institutional authority to bind that organization.'
                ),
            },
            {
                'section_key': 't-medical',
                'group_name': 'legal',
                'display_order': 20,
                'heading': '2. No Medical Advice & Medical Device Regulatory Boundary (Cap. 244 & Cap. 253)',
                'body': (
                    '**Not Clinical Care or Practice of Medicine:** {{COMPANY_NAME}} is a healthcare technology and '
                    'biomedical software research organization, not a hospital, clinic, pharmacy, or licensed medical '
                    'practitioner. Under the **Medical Practitioners and Dentists Act (Cap. 253)** and the **Health Act, '
                    'No. 21 of 2017**, diagnosis, prescription, clinical triage, and patient treatment may be performed '
                    'exclusively by qualified, registered healthcare professionals. Nothing published on this website or '
                    'returned by any research prototype creates a doctor-patient relationship or replaces independent clinical judgment.\n\n'
                    '**Not a Registered Medical Device (SaMD):** Under the **Pharmacy and Poisons Act (Cap. 244)** and the '
                    '**Pharmacy and Poisons Board (PPB)** Guidelines on Registration of Medical Devices (including Software as '
                    'a Medical Device), clinical software intended for diagnostic or therapeutic use requires formal regulatory '
                    'evaluation and market authorization. Unless expressly accompanied by a published PPB registration certificate '
                    'or equivalent statutory clearance, no Multition model, API output, or Edge Appliance artifact may be used '
                    'for unsupervised clinical diagnosis, emergency triage, or patient dosing decisions.\n\n'
                    '**Medical Emergencies:** Never rely on this website or contact forms for a medical emergency. Patients '
                    'requiring urgent medical care in Kenya should contact emergency medical services or attend the nearest '
                    'licensed hospital immediately.'
                ),
            },
            {
                'section_key': 't-maturity',
                'group_name': 'legal',
                'display_order': 30,
                'heading': '3. Product Maturity Disclosures & Synthetic Educational Figures',
                'body': (
                    'In accordance with the **Consumer Protection Act, No. 46 of 2012** (prohibiting false, misleading, '
                    'or deceptive representations) and our internal scientific integrity standards:\n\n'
                    '- **Explicit Maturity Labeling:** Every Multition product specification (including Multition CardioAI, Multition MetabolicAI, Multition VisionAI, and Multition GenoAI) displays its exact stage along our eight-gate clinical maturity pathway (Concept, Research Prototype, Internal Validation, External Validation, Controlled Pilot, or Authorized Deployment).\n'
                    '- **Synthetic Interactive Demonstrations:** Figure 1 (the animated anatomical heart and Lead-II ECG paper strip) and Figure 2 (the 24-hour blood glucose trajectory explorer and cardiometabolic signal slider sandbox) on our homepage are purely synthetic, educational visual simulations generated mathematically in your browser. They do not represent real patients, clinical test results, or validated diagnostic algorithms.\n'
                    '- **No Implied Performance Guarantee:** Published internal benchmark metrics (such as ROC-AUC, sensitivity, specificity, or calibration error) apply strictly to the documented study dataset and protocol and must not be extrapolated to untested clinical populations without independent external validation.'
                ),
            },
            {
                'section_key': 't-commercial',
                'group_name': 'legal',
                'display_order': 40,
                'heading': '4. Institutional Licensing, Hosted APIs, Edge Appliances & Manuscript Fees',
                'body': (
                    'Multition provides distinct service tracks, each governed by clear contractual boundaries:\n\n'
                    '| Service Track | Governing Agreement & Commercial Rules |\n'
                    '| --- | --- |\n'
                    '| **Public Website & Approved Papers Library** | Free informational and open-access scholarly browsing governed by these Terms. |\n'
                    '| **Research Manuscript Submission & Publication Fees (Module M14)** | Optional submission or open-access Article Processing Charges (APCs) are displayed transparently in USD prior to checkout via Paystack. Fee waivers (full or partial for eligible East African / LMIC academic authors) must be requested and approved prior to payment. Publication decisions remain strictly independent of payment under double-blind peer review; payment does not guarantee acceptance. |\n'
                    '| **Hosted Model API Rental & Metered Inference** | Requires an executed institutional Master Services Agreement (MSA), Data Processing Agreement (DPA), and issued Bearer API credentials. Usage is subject to contracted quota limits, rate limits, monthly base + overage invoicing, and strict de-identification or DPA obligations. |\n'
                    '| **On-Premise Hospital Edge Appliance & OEM Perpetual Licensing** | Requires an executed Software License Agreement or Pilot MOU & DUA. Deployments rely on cryptographically signed license envelopes (Ed25519) and SHA-256 verified ONNX artifacts. Licensees must not bypass license guards, spoof hardware fingerprints, extract or redistribute encrypted weights beyond authorized scope, or deploy beyond permitted intended-use labels. |\n\n'
                    'Where any conflict arises between these general Website Terms and a signed institutional MSA, Pilot MOU/DUA, '
                    'or Software License Agreement executed by authorized officers of both parties, the terms of the signed '
                    'institutional agreement shall prevail for that engagement.'
                ),
            },
            {
                'section_key': 't-papers',
                'group_name': 'legal',
                'display_order': 50,
                'heading': '5. Research Submissions, Peer Review & Open-Access Papers Library',
                'body': (
                    'Authors submitting abstracts, manuscripts, code links, or fellowship applications through our Research '
                    'platform warrant and represent that:\n\n'
                    '1. The submission is original work free of plagiarism, data fabrication, or falsification, and all listed co-authors have consented to submission and disclosed conflicts of interest;\n'
                    '2. Any study involving human participants, clinical records, or biological specimens obtained valid ethics approval from an accredited ISERC/IRB (and NACOSTI research permit where conducted in Kenya) plus informed consent or lawful waiver;\n'
                    '3. No directly identifiable patient records (names, national IDs, unredacted DICOM headers, or facial photographs without explicit publication consent) are included in submitted files; and\n'
                    '4. Upon final named-editor approval and publication in the Approved Papers Library, the published record is made publicly available under the designated open-access SPDX license (typically CC-BY-4.0) with permanent scholarly attribution, subject to Multition\'s right to publish Expressions of Concern, Corrections, or Retractions where research integrity issues are later substantiated.'
                ),
            },
            {
                'section_key': 't-ip',
                'group_name': 'legal',
                'display_order': 60,
                'heading': '6. Intellectual Property Rights (Cap. 130, Cap. 506 & Cap. 509)',
                'body': (
                    'All intellectual property rights in the Multition website, software source code, API schemas, trained model '
                    'architectures and ONNX weights, Edge Appliance software, SDKs, documentation, logos, trade names ("Multition '
                    'Health Tech", "Multition CardioAI", "Multition MetabolicAI", "Multition VisionAI", "Multition GenoAI"), and '
                    'visual assets are owned by or lawfully licensed to {{COMPANY_NAME}} and protected under the '
                    '**Copyright Act, No. 12 of 2001 (Cap. 130)**, the **Trade Marks Act (Cap. 506)**, the **Industrial Property '
                    'Act, No. 3 of 2001 (Cap. 509)**, and applicable international treaties.\n\n'
                    '- **Permitted Public Use:** You may view, print, or cite public website pages for non-commercial informational, institutional evaluation, or academic reference purposes, provided copyright and attribution notices remain intact.\n'
                    '- **Open-Access Papers Exception:** Peer-reviewed papers published in our Approved Papers Library are governed by the explicit SPDX license displayed on each paper\'s record (e.g., CC-BY-4.0), allowing reuse with proper citation (DOI / BibTeX / RIS).\n'
                    '- **Prohibited Commercial Exploitation:** Except as expressly authorized in a signed license agreement or applicable open-source/open-access license, you may not copy, modify, resell, sublicense, frame, mirror, scrape at scale, or create derivative commercial products from Multition\'s proprietary software, APIs, or model artifacts.'
                ),
            },
            {
                'section_key': 't-aup',
                'group_name': 'legal',
                'display_order': 70,
                'heading': '7. Authorized Access, Security & Acceptable Use (CMCA No. 5 of 2018)',
                'body': (
                    'Multition Workspace, the Partner Validation Portal, internal API documentation, and administrative endpoints '
                    'are restricted strictly to authorized personnel and verified institutional partners. In alignment with the '
                    '**Computer Misuse and Cybercrimes Act, No. 5 of 2018 (CMCA 2018)**, all users are strictly prohibited from:\n\n'
                    '- **Unauthorized Access (Section 14 CMCA):** Attempting to access, probe, brute-force, or bypass authentication, RBAC permissions, MFA, or hidden administrative/API routes without explicit written authorization.\n'
                    '- **Unauthorized Interference & Denial of Service (Section 16 CMCA):** Introducing malware, ransomware, automated denial-of-service floods, SQL/script injection payloads, or excessive scraping that degrades service availability.\n'
                    '- **Unauthorized Interception (Section 17 CMCA):** Intercepting, eavesdropping on, or tampering with TLS sessions, HMAC webhooks, API bearer tokens, or Edge Appliance telemetry.\n'
                    '- **Credential & License Abuse:** Sharing personal staff or partner accounts, exposing API keys in public repositories, or circumventing Edge Appliance cryptographic license verification or model SHA-256 integrity checks.\n'
                    '- **Spam & Fraudulent Submissions:** Submitting automated spam, falsified ethics approvals, forged ORCID identities, or malicious file attachments through public forms.\n\n'
                    'All access attempts to restricted portals and APIs are continuously audit-logged. Suspected criminal cyber '
                    'offences may be reported to Kenyan law enforcement authorities and the **National KE-CIRT/CC**. Good-faith '
                    'security vulnerability disclosures may be sent responsibly to {{PRIVACY_EMAIL}}.'
                ),
            },
            {
                'section_key': 't-privacy',
                'group_name': 'legal',
                'display_order': 80,
                'heading': '8. Data Protection & Prohibition on Unlawful Health Data Uploads',
                'body': (
                    'Your use of our website and services is governed by our Privacy Policy & Data Protection Notice in full '
                    'compliance with the **Kenya Data Protection Act, No. 24 of 2019** and the **Digital Health Act, No. 15 of '
                    '2023**. You agree not to transmit any patient-identifiable health information, sensitive personal data of '
                    'third parties without lawful basis, or confidential medical records through public web forms or uncontracted '
                    'evaluation endpoints.'
                ),
            },
            {
                'section_key': 't-thirdparty',
                'group_name': 'legal',
                'display_order': 90,
                'heading': '9. Third-Party Services, Payment Gateways & External Links',
                'body': (
                    'Our platform integrates or links to third-party services such as Paystack (payment checkout), ORCID, DOI '
                    'resolvers, and regulatory references (such as ODPC or PPB). Multition does not control and is not responsible '
                    'for the content, uptime, security practices, or terms of independent third-party websites. Your use of '
                    'third-party payment or identity services is additionally subject to their respective terms and privacy policies.'
                ),
            },
            {
                'section_key': 't-warranties',
                'group_name': 'legal',
                'display_order': 100,
                'heading': '10. Disclaimer of Warranties & Service Availability',
                'body': (
                    'To the fullest extent permitted under Kenyan law, the public website, informational content, synthetic '
                    'educational simulations, and concept-stage documentation are provided on an **"AS IS"** and **"AS AVAILABLE"** '
                    'basis without warranties of any kind, whether express, implied, or statutory, including implied warranties '
                    'of merchantability, fitness for a particular clinical purpose, non-infringement, or uninterrupted error-free '
                    'operation. Commercial service level agreements (SLAs) apply solely where expressly executed in a signed '
                    'institutional MSA.'
                ),
            },
            {
                'section_key': 't-liability',
                'group_name': 'legal',
                'display_order': 110,
                'heading': '11. Limitation of Liability & Consumer Protection Savings (Act No. 46 of 2012)',
                'body': (
                    'To the maximum extent permitted by the Laws of Kenya, {{COMPANY_NAME}}, its founders, directors, '
                    'employees, researchers, and advisors shall not be liable for any indirect, incidental, consequential, special, '
                    'or punitive damages, loss of profits, loss of data, business interruption, or clinical outcomes arising from:\n\n'
                    '- Any unauthorized reliance on public website descriptions, synthetic figures, or concept-stage research outputs for medical diagnosis or patient treatment;\n'
                    '- Temporary service downtime, scheduled maintenance, or third-party network failures; or\n'
                    '- Unauthorized access or misuse resulting from a user\'s failure to safeguard credentials or API keys.\n\n'
                    'For free public website access, our aggregate liability for any direct claim shall not exceed **KES 10,000** '
                    '(or, for paid manuscript/commercial services not covered by a separate MSA, the total fees actually paid by '
                    'you to Multition in the twelve (12) months preceding the claim).\n\n'
                    '**Statutory Savings under Kenyan Law:** Nothing in these Terms excludes or limits liability for fraud, '
                    'fraudulent misrepresentation, gross negligence, willful misconduct, death or personal injury caused by '
                    'negligence, or any non-excludable consumer right under the **Consumer Protection Act, No. 46 of 2012** or '
                    'statutory right under the **Data Protection Act, 2019**.'
                ),
            },
            {
                'section_key': 't-indemnity',
                'group_name': 'legal',
                'display_order': 120,
                'heading': '12. Indemnification',
                'body': (
                    'You agree to indemnify and hold harmless {{COMPANY_NAME}} and its officers, staff, and research '
                    'collaborators from and against reasonable claims, losses, regulatory penalties, or legal costs arising directly '
                    'from: (a) your breach of these Terms; (b) your unlawful upload of unconsented patient-identifiable health data '
                    'in violation of the DPA 2019; (c) infringement of third-party intellectual property in a manuscript or content '
                    'you submit; or (d) any unauthorized clinical deployment of a non-authorized concept or prototype model.'
                ),
            },
            {
                'section_key': 't-termination',
                'group_name': 'legal',
                'display_order': 130,
                'heading': '13. Suspension, Revocation & Termination of Access',
                'body': (
                    'We reserve the right to suspend, throttle, or revoke access to public forms, API credentials, Partner Portal '
                    'accounts, or Edge Appliance licenses immediately and without prior notice if we reasonably suspect a security '
                    'threat, breach of CMCA 2018 or DPA 2019, non-payment of undisputed commercial invoices beyond contracted cure '
                    'periods, or unauthorized clinical misuse posing a patient safety risk. Sections relating to Medical Disclaimers, '
                    'Intellectual Property, Data Protection, Limitation of Liability, Indemnification, and Governing Law shall '
                    'survive termination.'
                ),
            },
            {
                'section_key': 't-force',
                'group_name': 'legal',
                'display_order': 140,
                'heading': '14. Force Majeure, Severability & Entire Agreement',
                'body': (
                    '- **Force Majeure:** Neither party shall be liable for delay or failure to perform obligations (other than payment of accrued undisputed fees) caused by events beyond reasonable control, including acts of God, power or submarine fibre-cable outages, widespread telecom failures, epidemic/pandemic restrictions, civil unrest, or lawful government directives.\n'
                    '- **Severability:** If any provision of these Terms is held invalid, illegal, or unenforceable by a Kenyan court or tribunal of competent jurisdiction, the remaining provisions shall continue in full force and effect.\n'
                    '- **No Waiver:** Failure by Multition to enforce any right or provision of these Terms shall not constitute a waiver of future enforcement.\n'
                    '- **Entire Agreement:** For public website visitors, these Terms together with our Privacy Policy and Accessibility Statement constitute the entire agreement between you and Multition.'
                ),
            },
            {
                'section_key': 't-disputes',
                'group_name': 'legal',
                'display_order': 150,
                'heading': '15. Governing Law & Dispute Resolution (Republic of Kenya)',
                'body': (
                    'These Terms and any dispute, controversy, or claim arising out of or in connection with them (including '
                    'non-contractual disputes) shall be governed by and construed exclusively in accordance with the '
                    '**Laws of the Republic of Kenya**, without regard to conflict-of-laws principles.\n\n'
                    '1. **Amicable Negotiation (30 Days):** Before initiating formal legal proceedings, the parties shall attempt in good faith to resolve any dispute through written notice and executive negotiation within thirty (30) calendar days.\n'
                    '2. **Mediation / Arbitration in Nairobi:** Any dispute not resolved through negotiation shall be referred to and finally resolved by arbitration seated in **Nairobi, Kenya**, conducted in the English language before a sole arbitrator appointed by mutual agreement (or failing agreement within 14 days, appointed by the Chairperson of the Chartered Institute of Arbitrators, Kenya Branch, or administered under the rules of the **Nairobi Centre for International Arbitration (NCIA)** pursuant to the **Arbitration Act, No. 4 of 1995 (Cap. 49)** and the **NCIA Act, No. 26 of 2013**).\n'
                    '3. **Court Jurisdiction & Interim Relief:** Nothing in this clause prevents either party from seeking urgent interim injunctive relief, intellectual property protection, or enforcement of an arbitral award before the **High Court of Kenya at Nairobi**, nor restricts a data subject\'s statutory right to lodge a complaint with the ODPC or pursue consumer remedies under Kenyan law.'
                ),
            },
            {
                'section_key': 't-contact',
                'group_name': 'legal',
                'display_order': 160,
                'heading': '16. Amendments & Official Legal Notices',
                'body': (
                    'We may revise these Terms periodically to reflect statutory amendments in Kenya, regulatory guidance from the '
                    'ODPC, PPB, or Digital Health Agency, or operational updates. Continued use of the website after publication of '
                    'revised Terms constitutes acceptance of the updated conditions.\n\n'
                    '**Official Legal & Compliance Contact:** {{COMPANY_NAME}}, {{LOCATION}}\n'
                    'Legal, Privacy & Security Notices: {{PRIVACY_EMAIL}}\n'
                    'General & Institutional Inquiries: {{CONTACT_EMAIL}}'
                ),
            },
        ],
    },
    # 11. LEGAL: ACCESSIBILITY STATEMENT
    {
        'slug': 'legal-accessibility',
        'nav_label': 'Accessibility Statement',
        'route_path': '/legal/accessibility/',
        'display_order': 110,
        'meta_title': 'Accessibility Statement | Multition Health Tech',
        'meta_description': 'Multition Health Tech commitment to clear, accessible, and low-bandwidth digital healthcare interfaces.',
        'eyebrow': 'Accessibility',
        'headline': 'Accessibility Statement',
        'lead_paragraph': 'Our commitment to clear, accessible, and low-bandwidth digital healthcare interfaces.',
        'sections': [
            {
                'section_key': 'accessibility-practices',
                'group_name': 'legal',
                'display_order': 10,
                'heading': 'Accessibility Practices',
                'body': (
                    '- Semantic HTML landmarks, logical heading hierarchy, and skip-to-content navigation.\n'
                    '- Full keyboard navigability with visible focus outlines across links, buttons, and forms.\n'
                    '- High-contrast typography calibrated against WCAG 2.1 AA contrast standards.\n'
                    '- Explicit form labels, descriptive error messages, and responsive mobile/tablet/desktop layouts.\n'
                    '- Lightweight stylesheets and vector icons designed to perform reliably on low-bandwidth connections.\n\n'
                    'If you encounter an accessibility barrier on our website, please report it to {{CONTACT_EMAIL}}.'
                ),
            },
        ],
    },
    # 12. PUBLIC RESEARCH: APPROVED PAPERS LIBRARY
    {
        'slug': 'papers',
        'nav_label': 'Approved Papers Library',
        'route_path': '/papers/',
        'display_order': 120,
        'meta_title': 'Approved Papers Library | Multition Health Tech',
        'meta_description': (
            'Peer-reviewed, validated open-access papers published by the Multition Research Institute with DOI, '
            'reproducibility badges, and BibTeX/RIS citations.'
        ),
        'eyebrow': 'Module M13 · Public Research Repository',
        'headline': 'Approved Papers Library',
        'lead_paragraph': (
            'Every paper listed here has passed structured independent peer review, six mandatory validation checks '
            '(plagiarism, references, ethics/consent, data/code availability, authorship/COI, and reproducible pipeline '
            'execution), and a logged named-editor approval decision. Manuscripts currently under review are strictly '
            'private and never appear here.'
        ),
        'sections': [],
    },
    # 13. PUBLIC RESEARCH: OPEN CALLS FOR RESEARCHERS
    {
        'slug': 'calls',
        'nav_label': 'Open Calls for Researchers',
        'route_path': '/research/calls/',
        'display_order': 130,
        'meta_title': 'Open Calls for Researchers | Multition Health Tech',
        'meta_description': (
            'Apply to join Multition Research Institute fellowships, computational or wet-lab tracks, and abstract calls.'
        ),
        'eyebrow': 'Module M11 · Researcher Recruitment & Abstract Calls',
        'headline': 'Open Calls for Researchers & Scientific Submissions',
        'lead_paragraph': (
            'Apply to join Multition Research Institute fellowships, computational or wet-lab tracks, peer-review panels, '
            'or submit original research abstracts for rigorous validation and publication.'
        ),
        'sections': [],
    },
    # 14. PUBLIC RESEARCH: SUBMIT RESEARCH ABSTRACT
    {
        'slug': 'submit-manuscript',
        'nav_label': 'Submit Research Abstract',
        'route_path': '/research/submit/',
        'display_order': 140,
        'meta_title': 'Submit Research Abstract | Multition Health Tech',
        'meta_description': (
            'Submit original biomedical or clinical AI abstracts for independent peer review and six-point validation.'
        ),
        'eyebrow': 'Modules M12 & M14 · Peer Review & Validation',
        'headline': 'Submit Research Abstract or Manuscript',
        'lead_paragraph': (
            'All submissions enter our private Under-Review editorial queue for six-point validation (plagiarism, '
            'references, ethics & consent, data & code availability, authorship/COI, and reproducibility) and independent '
            'peer review. Papers become public only after named-editor approval and verified USD Paystack publication fee '
            'or waiver.'
        ),
        'sections': [],
    },
]

from django.core.management.base import BaseCommand, CommandError

from security_ops.models import VulnerabilityScan
from security_ops.scanner import run_vulnerability_scan


class Command(BaseCommand):
    help = 'Run the built-in 6-domain vulnerability and hospital data protection scanner.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--fail-on-critical',
            action='store_true',
            help='Exit non-zero if any CRITICAL findings are detected (CI/CD security gate).',
        )

    def handle(self, *args, **options):
        scan = run_vulnerability_scan(trigger=VulnerabilityScan.TriggerType.CLI)
        self.stdout.write(self.style.SUCCESS(scan.summary))
        for finding in scan.findings.all():
            self.stdout.write(
                f'  [{finding.severity.upper():8s}] {finding.rule_code} - {finding.title} ({finding.affected_component})'
            )
        if options['fail_on_critical'] and scan.critical_count > 0:
            raise CommandError(f'Security gate failed: {scan.critical_count} CRITICAL finding(s) detected.')

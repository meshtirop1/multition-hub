"""Verify SMTP email configuration and optionally dispatch a test message."""

from django.conf import settings
from django.core.mail import get_connection, send_mail
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone


class Command(BaseCommand):
    help = 'Inspect active Django email/SMTP settings, test SMTP login, and optionally send a live test email.'

    def add_arguments(self, parser):
        parser.add_argument(
            'recipient',
            nargs='?',
            default='',
            help='Optional destination email address to send a live test email to.',
        )
        parser.add_argument(
            '--check-only',
            action='store_true',
            help='Only inspect settings and verify the SMTP handshake without sending a message.',
        )

    def handle(self, *args, **options):
        recipient = (options.get('recipient') or '').strip()
        check_only = bool(options.get('check_only'))

        backend = getattr(settings, 'EMAIL_BACKEND', '')
        host = getattr(settings, 'EMAIL_HOST', '')
        port = getattr(settings, 'EMAIL_PORT', 587)
        user = getattr(settings, 'EMAIL_HOST_USER', '')
        password_set = bool(getattr(settings, 'EMAIL_HOST_PASSWORD', ''))
        use_tls = getattr(settings, 'EMAIL_USE_TLS', False)
        use_ssl = getattr(settings, 'EMAIL_USE_SSL', False)
        timeout = getattr(settings, 'EMAIL_TIMEOUT', 15)
        from_email = getattr(settings, 'DEFAULT_FROM_EMAIL', '')

        self.stdout.write('Multition Email / SMTP Configuration Summary:')
        self.stdout.write(f'  EMAIL_BACKEND      : {backend}')
        self.stdout.write(f'  EMAIL_HOST         : {host or "(not set)"}')
        self.stdout.write(f'  EMAIL_PORT         : {port}')
        self.stdout.write(f'  EMAIL_HOST_USER    : {user or "(not set)"}')
        self.stdout.write(f'  EMAIL_HOST_PASSWORD: {"(configured)" if password_set else "(not set)"}')
        self.stdout.write(f'  EMAIL_USE_TLS      : {use_tls}')
        self.stdout.write(f'  EMAIL_USE_SSL      : {use_ssl}')
        self.stdout.write(f'  EMAIL_TIMEOUT      : {timeout}s')
        self.stdout.write(f'  DEFAULT_FROM_EMAIL : {from_email}')

        is_smtp = 'smtp' in backend.lower()
        if is_smtp and not host:
            raise CommandError(
                'SMTP backend is active but EMAIL_HOST is empty. Set EMAIL_HOST, EMAIL_HOST_USER, and '
                'EMAIL_HOST_PASSWORD in your .env file before testing.'
            )

        try:
            conn = get_connection(fail_silently=False)
            conn.open()
            conn.close()
            self.stdout.write(self.style.SUCCESS('[OK] Email backend connection opened and closed cleanly.'))
        except Exception as exc:
            raise CommandError(f'Email backend connection failed: {exc}') from exc

        if check_only or not recipient:
            if not recipient and not check_only:
                self.stdout.write(
                    self.style.NOTICE('Pass a recipient address to send a real test message: manage.py test_smtp you@domain.com')
                )
            return

        now_str = timezone.now().strftime('%Y-%m-%d %H:%M:%S %Z')
        subject = 'Multition Health Tech SMTP Verification Test'
        body = (
            'Hello,\n\n'
            'This is an automated test email sent via manage.py test_smtp from your Multition Health Tech platform.\n\n'
            f'Timestamp   : {now_str}\n'
            f'Backend     : {backend}\n'
            f'SMTP Host   : {host or "(console/local)"}\n'
            f'From Address: {from_email}\n\n'
            'If you received this message, outbound transactional email (password resets, staff invitations, '
            'publishing alerts, internship updates, and contact inquiries) is ready.\n'
        )
        try:
            sent = send_mail(
                subject=subject,
                message=body,
                from_email=from_email,
                recipient_list=[recipient],
                fail_silently=False,
            )
        except Exception as exc:
            raise CommandError(f'Sending test email to {recipient} failed: {exc}') from exc

        if sent:
            self.stdout.write(self.style.SUCCESS(f'[OK] Test email dispatched to {recipient}.'))
        else:
            raise CommandError(f'Django send_mail returned 0 for recipient {recipient}.')

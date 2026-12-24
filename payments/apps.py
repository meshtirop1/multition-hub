from django.apps import AppConfig


class PaymentsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'payments'
    verbose_name = 'Payments, Receipts & Revenue'

    def ready(self):
        from accounts.role_catalogue import DIVISION_MANAGER
        from accounts.role_registry import extend_role, register_actions
        from payments.fee_rules import PROPOSE_FEES

        register_actions('payments', {PROPOSE_FEES: 'Propose what a fee costs. Finance approves it.'})
        extend_role(DIVISION_MANAGER, (PROPOSE_FEES,))

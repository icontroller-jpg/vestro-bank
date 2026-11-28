from django.urls import path

from . import views as v

urlpatterns = [
    path("oauth/token", v.TokenView.as_view()),
    path("whoami", v.WhoAmI.as_view()),
    path("accounts", v.Accounts.as_view()),
    path("transactions", v.Transactions.as_view()),
    path("ledger", v.Ledger.as_view()),
    path("ledger/integrity", v.LedgerIntegrity.as_view()),
    path("customers", v.Customers.as_view()),
    path("kyc-summary", v.KycSummary.as_view()),
    path("audit-events", v.AuditEvents.as_view()),
    path("audit-chain", v.AuditChain.as_view()),
    path("assets", v.Assets.as_view()),
]

import datetime
from decimal import Decimal

import pytest
from django.urls import reverse

from core.models import ImportFormat, Transaction, User, Wallet

IMPORT_FORMAT = {
    "date_column": "Data contabile",
    "date_format": "%d/%m/%Y",
    "amount_column": "Importo",
    "income_column": "",
    "expense_column": "",
    "description_column": "Descrizione",
    "decimal_separator": ",",
    "delimiter": ";",
    "negate_amounts": False,
}


@pytest.fixture
def user_client(api_client, user):
    api_client.force_login(user)
    # Write requests from an authenticated session need the CSRF token
    api_client.credentials(HTTP_X_CSRFTOKEN=api_client.get(reverse("api:me")).cookies["csrftoken"].value)
    return api_client


@pytest.fixture
def wallet(user):
    wallet = Wallet.objects.create(name="Bank", currency="EUR")
    wallet.owners.set([user])
    return wallet


@pytest.mark.django_db
class TestWalletListView:
    url = reverse("api:wallets")

    def test_list(self, user_client, user, wallet):
        archived = Wallet.objects.create(name="Old account", currency="USD", is_archived=True)
        archived.owners.set([user])
        Wallet.objects.create(name="Cash")

        response = user_client.get(self.url)

        assert response.status_code == 200
        assert [item["name"] for item in response.json()] == ["Bank", "Cash", "Old account"]
        assert response.json()[0] == {
            "id": wallet.pk,
            "name": "Bank",
            "currency": "EUR",
            "owners": [user.pk],
            "is_archived": False,
            "is_shared": False,
            "show_in_dashboard": True,
            "import_format": None,
            "created_at": wallet.created_at.isoformat().replace("+00:00", "Z"),
        }

    def test_list_anonymous(self, api_client):
        response = api_client.get(self.url)

        assert response.status_code == 403


@pytest.mark.django_db
class TestWalletCreate:
    url = reverse("api:wallets")

    def test_create(self, user_client, user):
        response = user_client.post(self.url, {"name": "Card", "currency": "USD", "owners": [user.pk]}, format="json")

        assert response.status_code == 201
        wallet = Wallet.objects.get()
        assert response.json()["id"] == wallet.pk
        assert wallet.name == "Card"
        assert wallet.currency == "USD"
        assert list(wallet.owners.all()) == [user]
        assert not wallet.is_archived
        assert not wallet.is_shared

    def test_create_joint(self, user_client, user):
        response = user_client.post(
            self.url, {"name": "Joint account", "owners": [user.pk], "is_shared": True}, format="json"
        )

        assert response.status_code == 201
        assert response.json()["owners"] == []
        wallet = Wallet.objects.get()
        assert wallet.is_shared
        # It belongs to the whole family
        assert not wallet.owners.exists()

    def test_create_with_many_owners(self, user_client, user):
        other = User.objects.create_user("luca@example.com")

        response = user_client.post(self.url, {"name": "Bank", "owners": [user.pk, other.pk]}, format="json")

        assert response.status_code == 400
        assert response.json() == {"owners": ["A personal wallet has exactly one owner."]}

    def test_create_default_currency(self, user_client, user):
        response = user_client.post(self.url, {"name": "Cash", "owners": [user.pk]}, format="json")

        assert response.status_code == 201
        assert Wallet.objects.get().currency == "EUR"

    def test_create_missing_fields(self, user_client):
        response = user_client.post(self.url, {}, format="json")

        assert response.status_code == 400
        assert set(response.json()) == {"name"}

    def test_create_without_owners(self, user_client):
        response = user_client.post(self.url, {"name": "Cash", "owners": []}, format="json")

        assert response.status_code == 400
        assert set(response.json()) == {"owners"}

    def test_create_unknown_owner(self, user_client):
        response = user_client.post(self.url, {"name": "Cash", "owners": [999]}, format="json")

        assert response.status_code == 400
        assert set(response.json()) == {"owners"}

    @pytest.mark.parametrize("currency", ["EU", "EURO", "eur", "E1R"])
    def test_create_invalid_currency(self, user_client, user, currency):
        response = user_client.post(
            self.url, {"name": "Cash", "currency": currency, "owners": [user.pk]}, format="json"
        )

        assert response.status_code == 400
        assert set(response.json()) == {"currency"}
        assert not Wallet.objects.exists()

    def test_create_with_import_format(self, user_client, user):
        response = user_client.post(
            self.url, {"name": "Bank", "owners": [user.pk], "import_format": IMPORT_FORMAT}, format="json"
        )

        assert response.status_code == 201
        assert response.json()["import_format"] == IMPORT_FORMAT
        assert Wallet.objects.get().import_format.date_column == "Data contabile"

    @pytest.mark.parametrize(
        "columns",
        [
            {"amount_column": ""},
            {"amount_column": "", "income_column": "Entrate"},
            {"amount_column": "", "expense_column": "Uscite"},
        ],
    )
    def test_create_import_format_without_amount(self, user_client, user, columns):
        response = user_client.post(
            self.url,
            {"name": "Bank", "owners": [user.pk], "import_format": {**IMPORT_FORMAT, **columns}},
            format="json",
        )

        assert response.status_code == 400
        assert response.json() == {
            "import_format": {"amount_column": ["Set the amount column, or both the income and the expense columns."]}
        }
        assert not Wallet.objects.exists()

    def test_create_import_format_with_income_and_expense(self, user_client, user):
        import_format = {**IMPORT_FORMAT, "amount_column": "", "income_column": "Entrate", "expense_column": "Uscite"}

        response = user_client.post(
            self.url, {"name": "Bank", "owners": [user.pk], "import_format": import_format}, format="json"
        )

        assert response.status_code == 201
        assert response.json()["import_format"] == import_format

    def test_create_without_csrf_token(self, api_client, user):
        api_client.force_login(user)

        response = api_client.post(self.url, {"name": "Cash", "owners": [user.pk]}, format="json")

        assert response.status_code == 403


@pytest.mark.django_db
class TestWalletDetail:
    @staticmethod
    def url(wallet):
        return reverse("api:wallet", args=[wallet.pk])

    def test_retrieve(self, user_client, wallet):
        response = user_client.get(self.url(wallet))

        assert response.status_code == 200
        assert response.json()["name"] == "Bank"

    def test_retrieve_not_owned(self, user_client):
        # No per-object permissions: every user sees every wallet
        wallet = Wallet.objects.create(name="Cash")

        response = user_client.get(self.url(wallet))

        assert response.status_code == 200

    def test_update(self, user_client, user, wallet):
        other = User.objects.create_user("luca@example.com")

        response = user_client.patch(self.url(wallet), {"name": "Main bank", "owners": [other.pk]}, format="json")

        assert response.status_code == 200
        wallet.refresh_from_db()
        assert wallet.name == "Main bank"
        assert list(wallet.owners.all()) == [other]

    def test_update_currency_is_ignored(self, user_client, wallet):
        response = user_client.patch(self.url(wallet), {"currency": "USD"}, format="json")

        assert response.status_code == 200
        wallet.refresh_from_db()
        assert wallet.currency == "EUR"

    def test_update_without_owners(self, user_client, wallet):
        response = user_client.patch(self.url(wallet), {"owners": []}, format="json")

        assert response.status_code == 400
        assert set(response.json()) == {"owners"}

    def test_update_to_joint_clears_the_owners(self, user_client, wallet):
        response = user_client.patch(self.url(wallet), {"is_shared": True}, format="json")

        assert response.status_code == 200
        assert not wallet.owners.exists()

    def test_update_joint_to_personal_needs_an_owner(self, user_client, user):
        joint = Wallet.objects.create(name="Joint", is_shared=True)

        response = user_client.patch(self.url(joint), {"is_shared": False}, format="json")
        assert response.status_code == 400
        assert response.json() == {"owners": ["A personal wallet has exactly one owner."]}

        response = user_client.patch(self.url(joint), {"is_shared": False, "owners": [user.pk]}, format="json")
        assert response.status_code == 200
        assert list(joint.owners.all()) == [user]

    def test_set_import_format(self, user_client, wallet):
        response = user_client.patch(self.url(wallet), {"import_format": IMPORT_FORMAT}, format="json")

        assert response.status_code == 200
        assert response.json()["import_format"] == IMPORT_FORMAT
        assert ImportFormat.objects.get(wallet=wallet).amount_column == "Importo"

    def test_replace_import_format(self, user_client, wallet):
        ImportFormat.objects.create(wallet=wallet, date_column="Date", amount_column="Amount", negate_amounts=True)

        response = user_client.patch(self.url(wallet), {"import_format": IMPORT_FORMAT}, format="json")

        assert response.status_code == 200
        assert response.json()["import_format"] == IMPORT_FORMAT
        assert not ImportFormat.objects.get(wallet=wallet).negate_amounts

    def test_partial_import_format(self, user_client, wallet):
        # The format is replaced as a whole, so its fields are required also by a partial update
        ImportFormat.objects.create(wallet=wallet, date_column="Date", amount_column="Amount")

        response = user_client.patch(self.url(wallet), {"import_format": {"amount_column": "Importo"}}, format="json")

        assert response.status_code == 400
        assert set(response.json()["import_format"]) == {"date_column"}
        assert ImportFormat.objects.get(wallet=wallet).amount_column == "Amount"

    def test_remove_import_format(self, user_client, wallet):
        ImportFormat.objects.create(wallet=wallet, date_column="Date", amount_column="Amount")

        response = user_client.patch(self.url(wallet), {"import_format": None}, format="json")

        assert response.status_code == 200
        assert response.json()["import_format"] is None
        assert not ImportFormat.objects.exists()

    def test_update_keeps_import_format(self, user_client, wallet):
        ImportFormat.objects.create(wallet=wallet, date_column="Date", amount_column="Amount")

        response = user_client.patch(self.url(wallet), {"name": "Main bank"}, format="json")

        assert response.status_code == 200
        assert response.json()["import_format"]["date_column"] == "Date"

    def test_archive(self, user_client, wallet):
        response = user_client.patch(self.url(wallet), {"is_archived": True}, format="json")

        assert response.status_code == 200
        wallet.refresh_from_db()
        assert wallet.is_archived

    def test_hide_from_dashboard(self, user_client, wallet):
        response = user_client.patch(self.url(wallet), {"show_in_dashboard": False}, format="json")

        assert response.status_code == 200
        wallet.refresh_from_db()
        assert not wallet.show_in_dashboard

    def test_delete_not_allowed(self, user_client, wallet):
        response = user_client.delete(self.url(wallet))

        assert response.status_code == 405
        assert Wallet.objects.filter(pk=wallet.pk).exists()

    def test_anonymous(self, api_client, wallet):
        response = api_client.get(self.url(wallet))

        assert response.status_code == 403


@pytest.mark.django_db
class TestWalletOwnerListView:
    url = reverse("api:wallet-owners")

    def test_list(self, user_client, user):
        admin = User.objects.create_superuser("admin@example.com", "secret-pass")

        response = user_client.get(self.url)

        assert response.status_code == 200
        assert response.json() == [
            {"id": admin.pk, "email": "admin@example.com", "first_name": "", "last_name": ""},
            {"id": user.pk, "email": "mario@example.com", "first_name": "Mario", "last_name": "Rossi"},
        ]

    def test_anonymous(self, api_client):
        response = api_client.get(self.url)

        assert response.status_code == 403


@pytest.mark.django_db
class TestWalletBalanceView:
    @staticmethod
    def url(wallet):
        return reverse("api:wallet-balance", args=[wallet.pk])

    @staticmethod
    def create_transaction(wallet, day, amount, **fields):
        return Transaction.objects.create(
            wallet=wallet, date=datetime.date(2026, 11, day), amount=Decimal(amount), description="Shopping", **fields
        )

    def test_balance(self, user_client, wallet):
        self.create_transaction(wallet, 1, "1000")
        self.create_transaction(wallet, 10, "-40.50")
        # Later, or in another wallet
        self.create_transaction(wallet, 11, "-5")
        self.create_transaction(Wallet.objects.create(name="Cash"), 2, "-7")

        response = user_client.get(self.url(wallet), {"date": "2026-11-10"})

        assert response.status_code == 200
        assert response.json() == {"date": "2026-11-10", "balance": "959.50"}

    def test_balance_today(self, user_client, wallet):
        response = user_client.get(self.url(wallet))

        assert response.json() == {"date": datetime.date.today().isoformat(), "balance": "0.00"}

    def test_balance_invalid_date(self, user_client, wallet):
        response = user_client.get(self.url(wallet), {"date": "yesterday"})

        assert response.status_code == 400
        assert list(response.json()) == ["date"]

    def test_correct(self, user_client, user, wallet):
        self.create_transaction(wallet, 1, "1000")
        self.create_transaction(wallet, 20, "-100")

        response = user_client.post(
            self.url(wallet), {"date": "2026-11-15", "balance": "950.25", "notes": "Lost receipts"}, format="json"
        )

        assert response.status_code == 201
        adjustment = Transaction.objects.get(is_adjustment=True)
        assert response.json()["id"] == adjustment.pk
        assert response.json()["is_adjustment"] is True
        assert (adjustment.wallet, adjustment.date, adjustment.amount) == (
            wallet,
            datetime.date(2026, 11, 15),
            Decimal("-49.75"),
        )
        assert (adjustment.description, adjustment.notes, adjustment.category) == (
            "Balance correction",
            "Lost receipts",
            None,
        )
        # Like any other transaction, it is for whom the money of the wallet belongs to
        assert adjustment.beneficiary == user
        assert wallet.balance(datetime.date(2026, 11, 15)) == Decimal("950.25")

    def test_correct_translated(self, user_client, wallet):
        response = user_client.post(
            self.url(wallet), {"date": "2026-11-15", "balance": "10"}, format="json", HTTP_ACCEPT_LANGUAGE="it"
        )

        assert response.json()["description"] == "Correzione saldo"

    def test_correct_already_right(self, user_client, wallet):
        self.create_transaction(wallet, 1, "10")

        response = user_client.post(self.url(wallet), {"date": "2026-11-15", "balance": "10.00"}, format="json")

        assert response.status_code == 400
        assert response.json() == {"balance": ["The balance is already correct."]}
        assert Transaction.objects.count() == 1

    def test_correct_archived_wallet(self, user_client):
        archived = Wallet.objects.create(name="Old", is_archived=True)

        response = user_client.post(self.url(archived), {"date": "2026-11-15", "balance": "10"}, format="json")

        assert response.status_code == 400
        assert response.json() == {"wallet": ["This wallet is archived."]}

    def test_correct_invalid(self, user_client, wallet):
        response = user_client.post(self.url(wallet), {"balance": "abc"}, format="json")

        assert response.status_code == 400
        assert set(response.json()) == {"date", "balance"}

    def test_unknown_wallet(self, user_client):
        response = user_client.get(reverse("api:wallet-balance", args=[999]))

        assert response.status_code == 404

    def test_anonymous(self, api_client, wallet):
        response = api_client.get(self.url(wallet))

        assert response.status_code == 403

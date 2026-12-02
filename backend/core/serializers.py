from decimal import Decimal

from django.contrib.auth import authenticate
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from core.models import (
    BankMovement,
    Budget,
    Category,
    Contribution,
    ImportFormat,
    RecurringTransaction,
    Tag,
    Transaction,
    Transfer,
    User,
    Wallet,
)
from core.reconciliation import reconcile

# The transactions of a transfer change only through the transfer, which keeps them consistent
TRANSFER_LEG_ERROR = _("This transaction belongs to a transfer: edit the transfer instead.")
RECURRING_ENDED_ERROR = _("This recurring transaction has ended.")
# A balance correction depends on the balance when it was entered, so it is deleted and entered again instead
ADJUSTMENT_ERROR = _("This transaction corrects the balance: delete it and correct the balance again.")


def check_password(password, **user_fields):
    """Runs the Django password validators, raising the errors on the `password` field."""
    try:
        validate_password(password, User(**user_fields))
    except DjangoValidationError as e:
        raise serializers.ValidationError({"password": list(e.messages)})


class UserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ("id", "email", "first_name", "last_name", "is_staff")


class OwnerSerializer(serializers.ModelSerializer):
    """The users that can own a wallet, visible to everyone."""

    class Meta:
        model = User
        fields = ("id", "email", "first_name", "last_name")


class ImportFormatSerializer(serializers.ModelSerializer):
    class Meta:
        model = ImportFormat
        fields = (
            "date_column",
            "date_format",
            "amount_column",
            "income_column",
            "expense_column",
            "description_column",
            "decimal_separator",
            "delimiter",
            "negate_amounts",
        )

    def validate(self, attrs):
        if not attrs.get("amount_column") and not (attrs.get("income_column") and attrs.get("expense_column")):
            raise serializers.ValidationError(
                {"amount_column": _("Set the amount column, or both the income and the expense columns.")}
            )
        return attrs


class WalletSerializer(serializers.ModelSerializer):
    # A personal wallet has a single owner, a joint one belongs to the whole family and has none
    owners = serializers.PrimaryKeyRelatedField(many=True, required=False, queryset=User.objects.all())
    # How to read the bank statements of the wallet; null when they are not imported
    import_format = ImportFormatSerializer(required=False, allow_null=True)

    class Meta:
        model = Wallet
        fields = (
            "id",
            "name",
            "currency",
            "owners",
            "is_archived",
            "is_shared",
            "show_in_dashboard",
            "import_format",
            "created_at",
        )
        read_only_fields = ("created_at",)

    def get_fields(self):
        fields = super().get_fields()
        # Amounts are never converted, so the currency is fixed once the wallet exists
        if self.instance is not None:
            fields["currency"].read_only = True
        return fields

    def validate(self, attrs):
        # A partial update keeps the other values
        is_shared = attrs.get("is_shared", getattr(self.instance, "is_shared", False))
        if is_shared:
            attrs["owners"] = []
            return attrs
        owners = attrs.get("owners", list(self.instance.owners.all()) if self.instance is not None else [])
        if len(owners) != 1:
            raise serializers.ValidationError({"owners": _("A personal wallet has exactly one owner.")})
        return attrs

    def validate_import_format(self, value):
        # The format is replaced as a whole, also by a partial update, which would otherwise skip its missing fields
        if value is not None and self.partial:
            serializer = ImportFormatSerializer(data=self.initial_data["import_format"])
            serializer.is_valid(raise_exception=True)
            value = serializer.validated_data
        return value

    def create(self, validated_data):
        import_format = validated_data.pop("import_format", None)
        with transaction.atomic():
            instance = super().create(validated_data)
            self.save_import_format(instance, import_format)
        return instance

    def update(self, instance, validated_data):
        with transaction.atomic():
            if "import_format" in validated_data:
                self.save_import_format(instance, validated_data.pop("import_format"))
            instance = super().update(instance, validated_data)
        return instance

    @staticmethod
    def save_import_format(instance, data):
        if data is None:
            ImportFormat.objects.filter(wallet=instance).delete()
            # Clears the cached format, if any
            instance.import_format = None
        else:
            instance.import_format, _created = ImportFormat.objects.update_or_create(wallet=instance, defaults=data)


class LabelSerializer(serializers.ModelSerializer):
    class Meta:
        fields = ("id", "name", "color")

    def validate_name(self, value):
        # The database constraint ignores the case, the validators generated by DRF do not
        queryset = self.Meta.model.objects.filter(name__iexact=value)
        if self.instance is not None:
            queryset = queryset.exclude(pk=self.instance.pk)
        if queryset.exists():
            raise serializers.ValidationError(_("This name is already in use."))
        return value


class CategorySerializer(LabelSerializer):
    class Meta(LabelSerializer.Meta):
        model = Category
        fields = LabelSerializer.Meta.fields + ("icon",)


class TagSerializer(LabelSerializer):
    class Meta(LabelSerializer.Meta):
        model = Tag
        fields = LabelSerializer.Meta.fields + ("is_archived",)


class BudgetSerializer(serializers.ModelSerializer):
    class Meta:
        model = Budget
        fields = ("id", "category", "currency", "amount", "created_at")
        read_only_fields = ("created_at",)
        # The uniqueness is checked in validate(), with a clearer message
        validators = []

    def validate(self, attrs):
        # A partial update keeps the other values
        category = attrs.get("category", getattr(self.instance, "category", None))
        currency = attrs.get("currency", getattr(self.instance, "currency", Budget._meta.get_field("currency").default))
        queryset = Budget.objects.filter(category=category, currency=currency)
        if self.instance is not None:
            queryset = queryset.exclude(pk=self.instance.pk)
        if queryset.exists():
            raise serializers.ValidationError({"category": _("This category already has a budget in this currency.")})
        return attrs


class ContributionSerializer(serializers.ModelSerializer):
    # A month, e.g. 2026-11, like the filters of the reports
    start_month = serializers.DateField(format="%Y-%m", input_formats=["%Y-%m", "iso-8601"])

    class Meta:
        model = Contribution
        fields = ("id", "currency", "amount", "start_month", "created_at")
        read_only_fields = ("created_at",)
        # The uniqueness is checked in validate_currency(), with a clearer message
        extra_kwargs = {"currency": {"validators": Contribution._meta.get_field("currency").validators}}

    def validate_currency(self, value):
        queryset = Contribution.objects.filter(currency=value)
        if self.instance is not None:
            queryset = queryset.exclude(pk=self.instance.pk)
        if queryset.exists():
            raise serializers.ValidationError(_("This currency already has a family contribution."))
        return value

    def validate_start_month(self, value):
        return value.replace(day=1)


class MovementSerializer(serializers.ModelSerializer):
    """
    The fields shared by the transactions and the recurring transactions.

    Who they are for (`beneficiary`) is a user, or null for the family: when it is missing, a new one is for whom the
    money of its wallet belongs to, the owner of a personal wallet or the family for a joint one.
    """

    tags = serializers.PrimaryKeyRelatedField(many=True, required=False, queryset=Tag.objects.all())

    def validate(self, attrs):
        if self.instance is None and "beneficiary" not in attrs:
            attrs["beneficiary"] = attrs["wallet"].default_beneficiary
        return attrs

    def validate_wallet(self, value):
        # Archived wallets keep their transactions, but do not receive new ones
        if value.is_archived and (self.instance is None or self.instance.wallet != value):
            raise serializers.ValidationError(_("This wallet is archived."))
        return value

    def validate_tags(self, value):
        # Archived tags stay on their transactions, but are not given to new ones
        kept = set() if self.instance is None else set(self.instance.tags.all())
        archived = [tag for tag in value if tag.is_archived and tag not in kept]
        if archived:
            raise serializers.ValidationError(
                [_("The tag %(name)s is archived.") % {"name": tag.name} for tag in archived]
            )
        return value

    def validate_amount(self, value):
        if value == 0:
            raise serializers.ValidationError(_("The amount cannot be zero."))
        return value


class TransactionSerializer(MovementSerializer):
    class Meta:
        model = Transaction
        fields = (
            "id",
            "wallet",
            "date",
            "amount",
            "description",
            "category",
            "tags",
            "notes",
            "beneficiary",
            "transfer",
            "is_adjustment",
            "recurring_transaction",
            "created_at",
        )
        read_only_fields = ("transfer", "is_adjustment", "created_at")

    def get_fields(self):
        fields = super().get_fields()
        # A new transaction can register the next occurrence of a recurring transaction, which then moves on
        if self.instance is not None:
            fields["recurring_transaction"].read_only = True
        return fields

    def validate(self, attrs):
        if self.instance is not None and self.instance.transfer_id is not None:
            raise serializers.ValidationError(TRANSFER_LEG_ERROR)
        if self.instance is not None and self.instance.is_adjustment:
            raise serializers.ValidationError(ADJUSTMENT_ERROR)
        return super().validate(attrs)

    def validate_recurring_transaction(self, value):
        if value is not None and value.is_ended:
            raise serializers.ValidationError(RECURRING_ENDED_ERROR)
        return value

    def create(self, validated_data):
        with transaction.atomic():
            instance = super().create(validated_data)
            if instance.recurring_transaction is not None:
                instance.recurring_transaction.advance()
        return instance


class RecurringTransactionSerializer(MovementSerializer):
    is_ended = serializers.BooleanField(read_only=True)

    class Meta:
        model = RecurringTransaction
        fields = (
            "id",
            "wallet",
            "amount",
            "description",
            "category",
            "tags",
            "notes",
            "beneficiary",
            "frequency",
            "interval",
            "start_date",
            "end_date",
            "next_date",
            "is_ended",
            "created_at",
        )
        read_only_fields = ("next_date", "created_at")

    def validate(self, attrs):
        # A partial update keeps the other dates
        start_date = attrs.get("start_date", getattr(self.instance, "start_date", None))
        end_date = attrs.get("end_date", getattr(self.instance, "end_date", None))
        if end_date is not None and end_date < start_date:
            raise serializers.ValidationError({"end_date": _("The end date cannot precede the start date.")})
        return super().validate(attrs)

    def create(self, validated_data):
        validated_data["next_date"] = validated_data["start_date"]
        return super().create(validated_data)

    def update(self, instance, validated_data):
        instance = super().update(instance, validated_data)
        # A new schedule keeps the occurrences already registered or skipped
        instance.reschedule()
        instance.save(update_fields=["next_date"])
        return instance


class TransferSerializer(serializers.Serializer):
    """A transfer as a single movement of a positive amount, saved as its two transactions."""

    id = serializers.IntegerField(read_only=True)
    from_wallet = serializers.PrimaryKeyRelatedField(queryset=Wallet.objects.all())
    to_wallet = serializers.PrimaryKeyRelatedField(queryset=Wallet.objects.all())
    date = serializers.DateField()
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))
    description = serializers.CharField(max_length=Transaction._meta.get_field("description").max_length)
    notes = serializers.CharField(required=False, allow_blank=True)
    created_at = serializers.DateTimeField(read_only=True)

    @staticmethod
    def current(instance):
        outgoing, incoming = instance.legs
        return {
            "id": instance.pk,
            "from_wallet": outgoing.wallet,
            "to_wallet": incoming.wallet,
            "date": incoming.date,
            "amount": incoming.amount,
            "description": incoming.description,
            "notes": incoming.notes,
            "created_at": instance.created_at,
        }

    def to_representation(self, instance):
        return super().to_representation(self.current(instance))

    def validate(self, attrs):
        # A partial update keeps the other values
        if self.instance is not None:
            current = self.current(self.instance)
            attrs = {
                field: attrs.get(field, current[field]) for field in self.fields if field not in ("id", "created_at")
            }
            kept = {current["from_wallet"], current["to_wallet"]}
        else:
            kept = set()
        errors = {}
        for field in ("from_wallet", "to_wallet"):
            # Archived wallets keep their transfers, but do not receive new ones
            if attrs[field].is_archived and attrs[field] not in kept:
                errors[field] = _("This wallet is archived.")
        if attrs["from_wallet"] == attrs["to_wallet"]:
            errors["to_wallet"] = _("Choose a wallet different from the source one.")
        elif attrs["from_wallet"].currency != attrs["to_wallet"].currency:
            errors["to_wallet"] = _("The wallets must use the same currency.")
        if errors:
            raise serializers.ValidationError(errors)
        return attrs

    def create(self, validated_data):
        with transaction.atomic():
            instance = Transfer.objects.create()
            instance.legs = [Transaction(transfer=instance), Transaction(transfer=instance)]
            self.save_legs(instance, validated_data)
        return instance

    def update(self, instance, validated_data):
        with transaction.atomic():
            self.save_legs(instance, validated_data)
        return instance

    @staticmethod
    def save_legs(instance, data):
        wallets = (data["from_wallet"], data["to_wallet"])
        amounts = (-data["amount"], data["amount"])
        for leg, wallet, amount in zip(instance.legs, wallets, amounts):
            leg.wallet = wallet
            leg.amount = amount
            leg.date = data["date"]
            leg.description = data["description"]
            leg.notes = data.get("notes", "")
            leg.save()


class CategoryFilterField(serializers.PrimaryKeyRelatedField):
    """A category, or "none" for the transactions without one."""

    def to_internal_value(self, data):
        if data == "none":
            return None
        return super().to_internal_value(data)


class BeneficiaryFilterField(serializers.PrimaryKeyRelatedField):
    """A user, or "family" for the transactions for the whole family."""

    def to_internal_value(self, data):
        if data == "family":
            return None
        return super().to_internal_value(data)


class TransactionFilterSerializer(serializers.Serializer):
    """The query parameters that filter the transaction list; tags match when the transaction has any of them."""

    wallet = serializers.PrimaryKeyRelatedField(required=False, queryset=Wallet.objects.all())
    kind = serializers.ChoiceField(required=False, choices=["income", "expense", "transfer", "adjustment"])
    category = CategoryFilterField(required=False, queryset=Category.objects.all())
    tag = serializers.PrimaryKeyRelatedField(many=True, required=False, queryset=Tag.objects.all())
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)
    # The transfers are never for anyone
    beneficiary = BeneficiaryFilterField(required=False, queryset=User.objects.all())

    def validate(self, attrs):
        if "date_from" in attrs and "date_to" in attrs and attrs["date_from"] > attrs["date_to"]:
            raise serializers.ValidationError({"date_to": _("The end date cannot precede the start date.")})
        return attrs


class BalanceFilterSerializer(serializers.Serializer):
    date = serializers.DateField(required=False)


class BalanceAdjustmentSerializer(serializers.Serializer):
    """The real balance of a wallet at the end of a day: a transaction makes up the difference with the computed one."""

    date = serializers.DateField()
    balance = serializers.DecimalField(max_digits=12, decimal_places=2)
    notes = serializers.CharField(required=False, allow_blank=True)

    def validate(self, attrs):
        wallet = self.context["wallet"]
        # Archived wallets do not receive new transactions
        if wallet.is_archived:
            raise serializers.ValidationError({"wallet": [_("This wallet is archived.")]})
        attrs["amount"] = attrs["balance"] - wallet.balance(attrs["date"])
        if attrs["amount"] == 0:
            raise serializers.ValidationError({"balance": [_("The balance is already correct.")]})
        return attrs

    def create(self, validated_data):
        wallet = self.context["wallet"]
        return Transaction.objects.create(
            wallet=wallet,
            date=validated_data["date"],
            amount=validated_data["amount"],
            description=str(_("Balance correction")),
            notes=validated_data.get("notes", ""),
            beneficiary=wallet.default_beneficiary,
            is_adjustment=True,
        )


class TransactionImportSerializer(serializers.Serializer):
    file = serializers.FileField()


class BankMovementSerializer(serializers.ModelSerializer):
    """A movement of a bank statement: only the ignored flag can be changed."""

    # The transaction that reconciles it, or null
    transaction = serializers.SerializerMethodField()

    class Meta:
        model = BankMovement
        fields = ("id", "wallet", "date", "amount", "description", "is_ignored", "transaction", "created_at")
        read_only_fields = ("wallet", "date", "amount", "description", "created_at")

    def get_transaction(self, instance):
        # A list passes the reconciliation of all its wallets
        matches = self.context.get("matches")
        if matches is None:
            matches = reconcile([instance.wallet_id])
        return matches.get(instance.pk)


class BankMovementFilterSerializer(serializers.Serializer):
    """
    The query parameters of the bank movements: the missing ones are neither reconciled nor ignored, and their wallets
    are not archived, as they do not receive new transactions.
    """

    wallet = serializers.PrimaryKeyRelatedField(required=False, queryset=Wallet.objects.all())
    status = serializers.ChoiceField(required=False, choices=["missing", "reconciled", "ignored"])


class MonthFilterSerializer(serializers.Serializer):
    """The month of a report, e.g. 2026-11; the current one by default."""

    month = serializers.DateField(required=False, input_formats=["%Y-%m"])


class DashboardFilterSerializer(MonthFilterSerializer):
    """The query parameters of the dashboard: the month and a wallet."""

    wallet = serializers.PrimaryKeyRelatedField(required=False, queryset=Wallet.objects.all())


class AdminUserSerializer(serializers.ModelSerializer):
    """Manages the other users; `is_staff` marks the admins, which are also superusers for the Django admin."""

    password = serializers.CharField(trim_whitespace=False, write_only=True)

    class Meta:
        model = User
        fields = (
            "id",
            "email",
            "first_name",
            "last_name",
            "is_staff",
            "is_active",
            "date_joined",
            "last_login",
            "password",
        )
        read_only_fields = ("date_joined", "last_login")

    def get_fields(self):
        fields = super().get_fields()
        # When editing, a missing password keeps the current one
        fields["password"].required = self.instance is None
        return fields

    def validate(self, attrs):
        # Admins cannot lock themselves out: this also keeps at least one active admin
        if self.instance is not None and self.instance == self.context["request"].user:
            errors = {
                field: _("You cannot change this on your own account.")
                for field in ("is_staff", "is_active")
                if field in attrs and attrs[field] != getattr(self.instance, field)
            }
            if errors:
                raise serializers.ValidationError(errors)
        if "password" in attrs:
            check_password(
                attrs["password"],
                **{
                    field: attrs.get(field, getattr(self.instance, field, ""))
                    for field in ("email", "first_name", "last_name")
                },
            )
        return attrs

    def create(self, validated_data):
        validated_data["is_superuser"] = validated_data.get("is_staff", False)
        return User.objects.create_user(**validated_data)

    def update(self, instance, validated_data):
        password = validated_data.pop("password", None)
        if password is not None:
            instance.set_password(password)
        if "is_staff" in validated_data:
            validated_data["is_superuser"] = validated_data["is_staff"]
        return super().update(instance, validated_data)


class SetupSerializer(serializers.ModelSerializer):
    password = serializers.CharField(trim_whitespace=False, write_only=True)

    class Meta:
        model = User
        fields = ("email", "first_name", "last_name", "password")

    def validate(self, attrs):
        check_password(**attrs)
        return attrs

    def create(self, validated_data):
        # The first user manages the instance, so it can also use the Django admin
        return User.objects.create_superuser(**validated_data)


class LoginSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(trim_whitespace=False, write_only=True)

    def validate(self, attrs):
        user = authenticate(self.context["request"], email=attrs["email"], password=attrs["password"])
        if user is None:
            raise serializers.ValidationError(_("Invalid email or password."), code="authorization")
        attrs["user"] = user
        return attrs

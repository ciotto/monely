from decimal import Decimal

from django.db.models import OuterRef, Subquery, Sum

from core.models import Contribution, Transaction, User, Wallet
from core.reports import add_months, amount

# What moves the contributions: the transfers, the expenses that a member paid for someone else and the ones that
# someone else (the family or another member) paid for them
FIELDS = ("transfers", "paid_for_others", "paid_by_others")


def wallet_holders():
    """
    Who the money of each wallet belongs to, as {id: (currency, owner id)}: the owner of a personal wallet, or None for
    the family on a joint one. The personal wallets without a single owner are left out.
    """
    holders = {}
    for wallet in Wallet.objects.prefetch_related("owners"):
        owners = wallet.owners.all()
        if wallet.is_shared:
            holders[wallet.pk] = (wallet.currency, None)
        elif len(owners) == 1:
            holders[wallet.pk] = (wallet.currency, owners[0].pk)
    return holders


def build_family_balance(month):
    """
    How much each member of the family has to transfer to the joint wallets, so that they all contribute in equal
    measure; the members are all the active users, and amounts are never converted, so each currency is on its own.

    Every month from the first one of the contribution to the selected one, each member owes an equal share of it. The
    money of a personal wallet belongs to its owner, the one of a joint wallet to the family: whenever it moves from one
    to another, it moves a contribution too.

    - A transfer gives the contribution to who sends it and takes it from who receives it: to or from the joint wallets,
      or between the personal wallets of two members, which settle between themselves.
    - An expense (or a refund) for someone else than who pays it does the same: a shared expense paid from a personal
      wallet, a personal expense paid from a joint wallet, an expense paid for another member.

    The totals are cumulative, so a settlement counts only once: whoever contributed more than due raises the level that
    the others have to reach.
    """
    end = add_months(month, 1)
    members = list(User.objects.filter(is_active=True).order_by("email"))
    holders = wallet_holders()
    archived = set(Wallet.objects.filter(is_archived=True).values_list("pk", flat=True))
    currencies = []
    for contribution in Contribution.objects.all():
        # The wallets in the currency of the contribution, and who their money belongs to
        sources = {pk: holder for pk, (currency, holder) in holders.items() if currency == contribution.currency}
        transactions = Transaction.objects.filter(
            wallet__in=sources, date__gte=contribution.start_month, date__lt=end
        ).order_by()
        # The personal wallets that can still send a transfer, by owner
        active = {}
        for pk in sources.keys() - archived:
            if sources[pk] is not None:
                active.setdefault(sources[pk], []).append(pk)
        paid = {(user.pk, field): Decimal(0) for user in members for field in FIELDS}

        def move(payer, beneficiary, total, fields):
            # The contribution goes from the beneficiary to the payer, either of them may be the family or inactive
            if payer != beneficiary:
                for user, sign, field in ((payer, -1, fields[0]), (beneficiary, 1, fields[1])):
                    if (user, field) in paid:
                        paid[(user, field)] += sign * total

        # Only the outgoing leg of a transfer, which knows the incoming one
        other_leg = (
            Transaction.objects.filter(transfer=OuterRef("transfer")).exclude(pk=OuterRef("pk")).values("wallet")
        )
        for row in (
            transactions.filter(transfer__isnull=False, amount__lt=0)
            .annotate(other_wallet=Subquery(other_leg[:1]))
            .values("wallet", "other_wallet")
            .annotate(total=Sum("amount"))
        ):
            # A transfer to a personal wallet without a single owner is ignored
            if row["other_wallet"] in sources:
                move(sources[row["wallet"]], sources[row["other_wallet"]], row["total"], ("transfers", "transfers"))
        # The balance corrections are not for anyone
        for row in (
            transactions.filter(transfer=None, is_adjustment=False)
            .values("wallet", "beneficiary")
            .annotate(total=Sum("amount"))
        ):
            move(sources[row["wallet"]], row["beneficiary"], row["total"], ("paid_for_others", "paid_by_others"))

        start = contribution.start_month
        months = max(0, (end.year - start.year) * 12 + end.month - start.month)
        # The members include who is asking, so they are never none
        due = (contribution.amount * months / len(members)).quantize(Decimal("0.01"))
        contributions = {user.pk: sum(paid[(user.pk, field)] for field in FIELDS) for user in members}
        level = max([due, *contributions.values()])
        joint_wallets = Wallet.objects.filter(is_shared=True, is_archived=False, currency=contribution.currency)
        currencies.append(
            {
                "id": contribution.pk,
                "currency": contribution.currency,
                "amount": amount(contribution.amount),
                "start_month": start.strftime("%Y-%m"),
                "months": months,
                "due": amount(due),
                "level": amount(level),
                # Where the members can transfer their share
                "wallets": [{"id": wallet.pk, "name": wallet.name} for wallet in joint_wallets.order_by("name")],
                "members": [
                    {
                        "id": user.pk,
                        "email": user.email,
                        "first_name": user.first_name,
                        "last_name": user.last_name,
                        **{field: amount(paid[(user.pk, field)]) for field in FIELDS},
                        "paid": amount(contributions[user.pk]),
                        "suggested": amount(level - contributions[user.pk]),
                        "wallets": sorted(active.get(user.pk, [])),
                    }
                    for user in members
                ],
            }
        )
    return {"month": month.strftime("%Y-%m"), "currencies": currencies}

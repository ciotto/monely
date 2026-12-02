<script setup>
import { computed, onMounted, reactive, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { useRoute, useRouter } from "vue-router";

import { apiFetch } from "@/api/client";
import { formatAmount, formatDate, today } from "@/format";

const { locale } = useI18n();
const route = useRoute();
const router = useRouter();
const walletId = Number(route.params.id);
const wallet = ref(null);
// The real balance at the end of the day: a balance correction makes up the difference with the computed one
const form = reactive({ date: today(), balance: "", notes: "" });
// The balance computed from the transactions at the end of the chosen day
const computedBalance = ref(null);
const difference = computed(() =>
  form.balance === "" || computedBalance.value === null ? null : Number(form.balance) - Number(computedBalance.value),
);
// Messages coming from the backend are already translated, the others are i18n keys
const fieldErrors = ref({});
const error = ref(null);
const submitting = ref(false);

async function loadBalance() {
  computedBalance.value = null;
  // An incomplete date is not sent
  if (!form.date) {
    return;
  }
  try {
    computedBalance.value = (await apiFetch(`/wallets/${walletId}/balance/?date=${form.date}`)).balance;
  } catch {
    error.value = "walletBalance.errors.load";
  }
}

watch(() => form.date, loadBalance);

onMounted(async () => {
  try {
    wallet.value = await apiFetch(`/wallets/${walletId}/`);
  } catch {
    error.value = "walletBalance.errors.load";
    return;
  }
  await loadBalance();
});

async function submit() {
  error.value = null;
  fieldErrors.value = {};
  submitting.value = true;
  try {
    await apiFetch(`/wallets/${walletId}/balance/`, {
      method: "POST",
      body: { ...form, balance: String(form.balance) },
    });
    // The correction is listed among the transactions of the wallet
    await router.push({ name: "transactions", query: { wallet: walletId } });
  } catch (e) {
    if (e.status === 400) {
      fieldErrors.value = e.data;
      error.value = "walletBalance.errors.invalid";
    } else {
      error.value = "walletBalance.errors.generic";
    }
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <section class="mx-auto max-w-lg">
    <h1 class="text-2xl font-semibold">
      {{ $t("walletBalance.title") }}<template v-if="wallet"> · {{ wallet.name }}</template>
    </h1>
    <p class="mt-1 text-slate-500">{{ $t("walletBalance.intro") }}</p>
    <p v-if="error" role="alert" class="mt-6 rounded bg-red-50 px-3 py-2 text-sm text-expense">
      {{ $t(error) }}
      <span v-for="message in fieldErrors.wallet" :key="message" class="block">{{ message }}</span>
    </p>
    <form v-if="wallet" class="mt-6 space-y-4 rounded-lg border border-slate-200 bg-white p-6" @submit.prevent="submit">
      <label class="block">
        <span class="text-sm font-medium">{{ $t("walletBalance.fields.date") }}</span>
        <input
          v-model="form.date"
          type="date"
          name="date"
          required
          class="mt-1 block w-full rounded border border-slate-300 px-3 py-2 focus:border-brand focus:outline-none"
        />
        <span v-for="message in fieldErrors.date" :key="message" class="mt-1 block text-sm text-expense">
          {{ message }}
        </span>
      </label>
      <p v-if="computedBalance !== null" data-computed class="text-sm text-slate-500">
        {{
          $t("walletBalance.computed", {
            date: formatDate(form.date, locale),
            balance: formatAmount(computedBalance, wallet.currency, locale, "auto"),
          })
        }}
      </p>
      <label class="block">
        <span class="text-sm font-medium">{{ $t("walletBalance.fields.balance", { currency: wallet.currency }) }}</span>
        <input
          v-model="form.balance"
          type="number"
          name="balance"
          step="0.01"
          required
          class="mt-1 block w-full rounded border border-slate-300 px-3 py-2 focus:border-brand focus:outline-none"
        />
        <span v-for="message in fieldErrors.balance" :key="message" class="mt-1 block text-sm text-expense">
          {{ message }}
        </span>
      </label>
      <p
        v-if="difference !== null"
        data-difference
        class="text-sm"
        :class="difference < 0 ? 'text-expense' : difference > 0 ? 'text-income' : 'text-slate-500'"
      >
        {{
          difference === 0
            ? $t("walletBalance.noDifference")
            : $t("walletBalance.difference", { amount: formatAmount(difference, wallet.currency, locale) })
        }}
      </p>
      <label class="block">
        <span class="text-sm font-medium">{{ $t("walletBalance.fields.notes") }}</span>
        <textarea
          v-model="form.notes"
          name="notes"
          rows="2"
          :placeholder="$t('walletBalance.notesPlaceholder')"
          class="mt-1 block w-full rounded border border-slate-300 px-3 py-2 focus:border-brand focus:outline-none"
        />
      </label>
      <div class="flex gap-2">
        <button
          type="submit"
          :disabled="submitting"
          class="flex-1 rounded bg-brand px-4 py-2 font-medium text-white hover:bg-brand-dark disabled:opacity-60"
        >
          {{ $t("walletBalance.save") }}
        </button>
        <RouterLink
          :to="{ name: 'wallets' }"
          class="flex-1 rounded border border-slate-300 px-4 py-2 text-center font-medium hover:border-brand"
        >
          {{ $t("walletBalance.cancel") }}
        </RouterLink>
      </div>
    </form>
  </section>
</template>

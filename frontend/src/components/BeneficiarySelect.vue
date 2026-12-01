<script setup>
import { computed } from "vue";

import { memberName } from "@/family";

// Who a transaction is for: a user, or null for the whole family
const beneficiary = defineModel({ type: Number, default: null });
// The family is the empty option: a null value would leave it without one
const selected = computed({
  get: () => beneficiary.value ?? "",
  set: (value) => {
    beneficiary.value = value === "" ? null : value;
  },
});

defineProps({
  // The users to choose from, as returned by the wallet owners
  users: { type: Array, required: true },
  // The i18n key of the hint below the field
  hint: { type: String, required: true },
  // The messages of the backend, already translated
  errors: { type: Array, default: () => [] },
});
</script>

<template>
  <label class="block">
    <span class="text-sm font-medium">{{ $t("beneficiary.label") }}</span>
    <select
      v-model="selected"
      name="beneficiary"
      class="mt-1 block w-full rounded border border-slate-300 bg-white px-3 py-2 focus:border-brand focus:outline-none"
    >
      <option value="">{{ $t("beneficiary.family") }}</option>
      <option v-for="user in users" :key="user.id" :value="user.id">{{ memberName(user) }}</option>
    </select>
    <span class="mt-1 block text-sm text-slate-500">{{ $t(hint) }}</span>
    <span v-for="message in errors" :key="message" class="mt-1 block text-sm text-expense">{{ message }}</span>
  </label>
</template>

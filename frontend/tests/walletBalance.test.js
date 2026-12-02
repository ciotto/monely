import { enableAutoUnmount, flushPromises } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { auth } from "@/auth";
import { setLocale } from "@/i18n";

import { mockFetch, mountAt, page, USER } from "./helpers";

const WALLET = { id: 1, name: "Bank", currency: "EUR", owners: [1], is_archived: false, show_in_dashboard: true };
const OWNERS = [{ id: 1, email: "anna@example.com", first_name: "Anna", last_name: "" }];
// The requests of the page, with the balance computed today and at the end of November 10
const RESPONSES = {
  "GET /api/auth/me/": [200, USER],
  "GET /api/wallets/1/": [200, WALLET],
  "GET /api/wallets/1/balance/?date=2026-11-12": [200, { date: "2026-11-12", balance: "1250.40" }],
  "GET /api/wallets/1/balance/?date=2026-11-10": [200, { date: "2026-11-10", balance: "-20.00" }],
};

// Mounted apps would otherwise keep reacting to the shared auth state of the next tests
enableAutoUnmount(afterEach);

describe("balance correction", () => {
  beforeEach(() => {
    setLocale("en");
    Object.assign(auth, { user: null, ready: false, setupRequired: false });
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date(2026, 10, 12, 10, 0));
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  async function submit(wrapper) {
    await wrapper.find("form").trigger("submit");
    await flushPromises();
  }

  it("corrects the balance of a wallet from the wallet list", async () => {
    const fetch = mockFetch({
      ...RESPONSES,
      "GET /api/wallets/": [200, [WALLET]],
      "GET /api/wallets/owners/": [200, OWNERS],
      "POST /api/wallets/1/balance/": [201, {}],
      "GET /api/categories/": [200, []],
      "GET /api/tags/": [200, []],
      "GET /api/recurring-transactions/due/": [200, []],
      "GET /api/transactions/?wallet=1": [200, page([])],
    });
    const { wrapper, router } = await mountAt("/wallets");
    await wrapper.find("a[href='/wallets/1/balance']").trigger("click");
    await flushPromises();
    expect(wrapper.find("h1").text()).toBe("Correct balance · Bank");
    expect(wrapper.find("input[name=date]").element.value).toBe("2026-11-12");
    expect(wrapper.find("[data-computed]").text()).toBe("Computed balance at the end of Nov 12, 2026: €1,250.40.");
    expect(wrapper.find("[data-difference]").exists()).toBe(false);

    await wrapper.find("input[name=date]").setValue("2026-11-10");
    await flushPromises();
    expect(wrapper.find("[data-computed]").text()).toBe("Computed balance at the end of Nov 10, 2026: -€20.00.");
    await wrapper.find("input[name=balance]").setValue("-32.5");
    expect(wrapper.find("[data-difference]").text()).toBe("Correction: -€12.50.");
    expect(wrapper.find("[data-difference]").classes()).toContain("text-expense");
    await wrapper.find("textarea[name=notes]").setValue("Lost receipts");
    await submit(wrapper);
    const [url, { method, body }] = fetch.mock.calls.find(([, options]) => options.method === "POST");
    expect([url, method]).toEqual(["/api/wallets/1/balance/", "POST"]);
    expect(JSON.parse(body)).toEqual({ date: "2026-11-10", balance: "-32.5", notes: "Lost receipts" });
    // The correction is listed among the transactions of the wallet
    expect(router.currentRoute.value.fullPath).toBe("/transactions?wallet=1");
  });

  it("shows the difference with the computed balance", async () => {
    mockFetch(RESPONSES);
    const { wrapper } = await mountAt("/wallets/1/balance");
    await wrapper.find("input[name=balance]").setValue("1300.40");
    expect(wrapper.find("[data-difference]").text()).toBe("Correction: +€50.00.");
    expect(wrapper.find("[data-difference]").classes()).toContain("text-income");
    await wrapper.find("input[name=balance]").setValue("1250.4");
    expect(wrapper.find("[data-difference]").text()).toBe("The balance is already correct.");
    expect(wrapper.find("[data-difference]").classes()).toContain("text-slate-500");
  });

  it("does not compute the balance of an incomplete date", async () => {
    const fetch = mockFetch(RESPONSES);
    const { wrapper } = await mountAt("/wallets/1/balance");
    const calls = fetch.mock.calls.length;
    await wrapper.find("input[name=date]").setValue("");
    await flushPromises();
    expect(fetch.mock.calls).toHaveLength(calls);
    expect(wrapper.find("[data-computed]").exists()).toBe(false);
    await wrapper.find("input[name=balance]").setValue("10");
    expect(wrapper.find("[data-difference]").exists()).toBe(false);
  });

  it("shows the errors returned by the backend", async () => {
    mockFetch({
      ...RESPONSES,
      "POST /api/wallets/1/balance/": [
        400,
        { wallet: ["This wallet is archived."], balance: ["The balance is already correct."], date: ["Bad date."] },
      ],
    });
    const { wrapper, router } = await mountAt("/wallets/1/balance");
    await wrapper.find("input[name=balance]").setValue("1250.40");
    await submit(wrapper);
    // The errors that are not about a field of the form are shown with the alert
    const alert = wrapper.find("[role=alert]");
    expect(alert.text()).toContain("Check the fields below.");
    expect(alert.find("span").text()).toBe("This wallet is archived.");
    expect(wrapper.find("form").text()).toContain("The balance is already correct.");
    expect(wrapper.find("form").text()).toContain("Bad date.");
    expect(wrapper.find("button[type=submit]").attributes("disabled")).toBeUndefined();
    expect(router.currentRoute.value.name).toBe("wallet-balance");
  });

  it("shows a generic error when saving fails", async () => {
    mockFetch({ ...RESPONSES, "POST /api/wallets/1/balance/": [500, {}] });
    const { wrapper } = await mountAt("/wallets/1/balance");
    await wrapper.find("input[name=balance]").setValue("10");
    await submit(wrapper);
    expect(wrapper.find("[role=alert]").text()).toBe("Unable to correct the balance: try again later.");
  });

  it("shows an error when the wallet cannot be loaded", async () => {
    mockFetch({ "GET /api/auth/me/": [200, USER] });
    const { wrapper } = await mountAt("/wallets/1/balance");
    expect(wrapper.find("[role=alert]").text()).toBe("Unable to load the wallet.");
    expect(wrapper.find("form").exists()).toBe(false);
  });

  it("shows an error when the balance cannot be computed", async () => {
    mockFetch({ "GET /api/auth/me/": [200, USER], "GET /api/wallets/1/": [200, WALLET] });
    const { wrapper } = await mountAt("/wallets/1/balance");
    expect(wrapper.find("[role=alert]").text()).toBe("Unable to load the wallet.");
    expect(wrapper.find("[data-computed]").exists()).toBe(false);
  });

  it("is in Italian", async () => {
    setLocale("it");
    mockFetch(RESPONSES);
    const { wrapper } = await mountAt("/wallets/1/balance");
    expect(wrapper.find("h1").text()).toBe("Correggi saldo · Bank");
    expect(wrapper.find("button[type=submit]").text()).toBe("Correggi");
  });
});

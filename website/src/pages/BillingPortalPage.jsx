import React, { useEffect, useState } from 'react';
import { useSearchParams, Link } from 'react-router-dom';
import {
  CheckCircle2,
  CreditCard,
  FileText,
  Globe,
  Landmark,
  LogOut,
  MessageSquare,
  RefreshCw,
  ShieldAlert,
} from 'lucide-react';
import Navbar from '../components/Navbar';
import {
  apiRequest,
  BILLING_TOKEN_KEY,
  fmtMoney,
  loadRazorpayScript,
  openReceiptHtml,
} from '../lib/api';

export default function BillingPortalPage() {
  const [params, setParams] = useSearchParams();
  const [token, setToken] = useState(() => localStorage.getItem(BILLING_TOKEN_KEY) || '');
  const [loginEmail, setLoginEmail] = useState('');
  const [loginPass, setLoginPass] = useState('');
  const [loginErr, setLoginErr] = useState('');
  const [busy, setBusy] = useState(false);

  const [subData, setSubData] = useState(null);
  const [currency, setCurrency] = useState('INR');
  const [cycle, setCycle] = useState('MONTHLY');
  const [tab, setTab] = useState('billing'); // billing | invoices | support

  const [utrRef, setUtrRef] = useState('');
  const [utrMethod, setUtrMethod] = useState('MANUAL_UPI');
  const [utrNotes, setUtrNotes] = useState('');
  const [notice, setNotice] = useState({ type: '', text: '' });

  // Support tickets
  const [tickets, setTickets] = useState([]);
  const [tSubj, setTSubj] = useState('');
  const [tCat, setTCat] = useState('BILLING');
  const [tBody, setTBody] = useState('');

  async function fetchSubscription(tok = token) {
    if (!tok) return;
    setBusy(true);
    try {
      const d = await apiRequest('/saas/my-subscription/', { token: tok });
      setSubData(d);
      if (d?.subscription?.preferred_currency) setCurrency(d.subscription.preferred_currency);
      if (d?.subscription?.billing_cycle && d.subscription.billing_cycle !== 'LIFETIME') {
        setCycle(d.subscription.billing_cycle);
      }
    } catch (ex) {
      if (ex.status === 401) {
        localStorage.removeItem(BILLING_TOKEN_KEY);
        setToken('');
        setSubData(null);
      } else {
        setNotice({ type: 'error', text: ex.message });
      }
    } finally {
      setBusy(false);
    }
  }

  async function fetchTickets(tok = token) {
    if (!tok) return;
    try {
      const d = await apiRequest('/saas/support/tickets/', { token: tok });
      setTickets(Array.isArray(d) ? d : d?.results || d?.tickets || []);
    } catch {
      /* ignore */
    }
  }

  useEffect(() => {
    if (!token) return;
    fetchSubscription(token);
    fetchTickets(token);
  }, [token]);

  // Auto-verify Stripe checkout return (?stripe_session_id=...)
  useEffect(() => {
    const sid = params.get('stripe_session_id');
    if (sid && token) {
      apiRequest('/saas/my-subscription/stripe/verify/', {
        method: 'POST',
        token,
        body: { session_id: sid },
      })
        .then((r) => {
          setNotice({ type: 'ok', text: r.message || 'Stripe payment verified and plan activated!' });
          params.delete('stripe_session_id');
          setParams(params, { replace: true });
          fetchSubscription(token);
        })
        .catch((ex) => setNotice({ type: 'error', text: ex.message }));
    }
  }, [params, token]);

  async function handleLogin(e) {
    e.preventDefault();
    setLoginErr('');
    setBusy(true);
    try {
      const res = await apiRequest('/auth/admin-login/', {
        method: 'POST',
        body: { email: loginEmail.trim(), password: loginPass },
      });
      const tok = res.access || res.token;
      if (!tok) throw new Error('Login failed: no token returned.');
      localStorage.setItem(BILLING_TOKEN_KEY, tok);
      setToken(tok);
    } catch (ex) {
      setLoginErr(ex.message);
    } finally {
      setBusy(false);
    }
  }

  function handleLogout() {
    localStorage.removeItem(BILLING_TOKEN_KEY);
    setToken('');
    setSubData(null);
  }

  async function handlePayRazorpay() {
    setNotice({ type: '', text: '' });
    setBusy(true);
    try {
      await loadRazorpayScript();
      const planCode = subData?.subscription?.plan?.code || 'OFFLINE_POS';
      const order = await apiRequest('/saas/my-subscription/create-checkout/', {
        method: 'POST',
        token,
        body: { plan_code: planCode, billing_cycle: cycle },
      });

      const rzp = new window.Razorpay({
        key: order.key_id,
        amount: order.amount,
        currency: order.currency || 'INR',
        name: 'FinovaPOS',
        description: `${order.plan_name || 'Retail POS'} (${order.billing_cycle})`,
        order_id: order.order_id,
        prefill: order.prefill || {},
        theme: { color: '#16A34A' },
        handler: async (resp) => {
          try {
            const ver = await apiRequest('/saas/my-subscription/verify-payment/', {
              method: 'POST',
              token,
              body: {
                razorpay_order_id: resp.razorpay_order_id,
                razorpay_payment_id: resp.razorpay_payment_id,
                razorpay_signature: resp.razorpay_signature,
              },
            });
            setNotice({ type: 'ok', text: ver.message || 'Payment verified! Workspace unlocked immediately.' });
            fetchSubscription(token);
          } catch (ex) {
            setNotice({ type: 'error', text: ex.message });
          }
        },
      });
      rzp.open();
    } catch (ex) {
      setNotice({ type: 'error', text: ex.message });
    } finally {
      setBusy(false);
    }
  }

  async function handlePayStripe() {
    setNotice({ type: '', text: '' });
    setBusy(true);
    try {
      const planCode = subData?.subscription?.plan?.code || 'OFFLINE_POS';
      const res = await apiRequest('/saas/my-subscription/stripe/create-checkout/', {
        method: 'POST',
        token,
        body: { plan_code: planCode, billing_cycle: cycle, currency },
      });
      const url = res.checkout_url || res.url;
      if (!url) throw new Error('No Stripe checkout URL returned.');
      window.location.href = url;
    } catch (ex) {
      setNotice({ type: 'error', text: ex.message });
      setBusy(false);
    }
  }

  async function handleManualUtr(e) {
    e.preventDefault();
    setNotice({ type: '', text: '' });
    setBusy(true);
    try {
      const planCode = subData?.subscription?.plan?.code || 'OFFLINE_POS';
      const res = await apiRequest('/saas/my-subscription/manual-payment/', {
        method: 'POST',
        token,
        body: {
          plan_code: planCode,
          billing_cycle: cycle,
          currency,
          method: utrMethod,
          utr_ref: utrRef.trim(),
          notes: utrNotes.trim(),
        },
      });
      setUtrRef('');
      setUtrNotes('');
      setNotice({ type: 'ok', text: res.message || 'Payment reference submitted for verification!' });
      fetchSubscription(token);
    } catch (ex) {
      setNotice({ type: 'error', text: ex.message });
    } finally {
      setBusy(false);
    }
  }

  async function handleCreateTicket(e) {
    e.preventDefault();
    setNotice({ type: '', text: '' });
    setBusy(true);
    try {
      await apiRequest('/saas/support/tickets/', {
        method: 'POST',
        token,
        body: { subject: tSubj.trim(), category: tCat, message: tBody.trim() },
      });
      setTSubj('');
      setTBody('');
      setNotice({ type: 'ok', text: 'Support ticket submitted! Our team will respond shortly.' });
      fetchTickets(token);
    } catch (ex) {
      setNotice({ type: 'error', text: ex.message });
    } finally {
      setBusy(false);
    }
  }

  const inputCls =
    'w-full rounded-lg border border-slate-700 bg-[#0B1120] px-3.5 py-2.5 text-sm text-white placeholder-slate-500 focus:border-emerald-500 focus:outline-none';

  if (!token) {
    return (
      <div className="min-h-screen bg-[#0B1120] text-slate-100">
        <Navbar />
        <main className="mx-auto max-w-md px-5 py-16">
          <div className="rounded-2xl border border-slate-800 bg-[#111827] p-7">
            <h1 className="text-xl font-bold text-white">Store Billing &amp; Renewal Portal</h1>
            <p className="mt-1 text-xs text-slate-400">
              Sign in with your FinovaPOS Store Owner email/mobile and password to pay, renew, or download invoices.
            </p>
            {loginErr && (
              <div className="mt-4 rounded-lg border border-red-500/30 bg-red-950/50 px-3 py-2 text-xs text-red-300">
                {loginErr}
              </div>
            )}
            <form onSubmit={handleLogin} className="mt-5 space-y-4">
              <div>
                <label className="mb-1 block text-xs font-medium text-slate-300">Email or Mobile</label>
                <input
                  required
                  value={loginEmail}
                  onChange={(e) => setLoginEmail(e.target.value)}
                  placeholder="owner@yourstore.com"
                  className={inputCls}
                />
              </div>
              <div>
                <label className="mb-1 block text-xs font-medium text-slate-300">Password</label>
                <input
                  type="password"
                  required
                  value={loginPass}
                  onChange={(e) => setLoginPass(e.target.value)}
                  placeholder="••••••••"
                  className={inputCls}
                />
              </div>
              <button
                type="submit"
                disabled={busy}
                className="w-full rounded-lg bg-emerald-600 py-2.5 text-sm font-semibold text-white hover:bg-emerald-500 disabled:opacity-60"
              >
                {busy ? 'Signing in…' : 'Sign In to Billing'}
              </button>
            </form>
            <p className="mt-4 text-center text-xs text-slate-400">
              New store?{' '}
              <Link to="/signup" className="font-semibold text-emerald-400 hover:underline">
                Start 30-day free trial
              </Link>
            </p>
          </div>
        </main>
      </div>
    );
  }

  const sub = subData?.subscription || {};
  const plan = sub?.plan || {};
  const usage = subData?.usage || {};
  const gw = subData?.payment_gateways || {};
  const manual = gw.manual_transfer || {};
  const invoices = subData?.invoices || [];
  const payable =
    currency === 'USD'
      ? cycle === 'YEARLY'
        ? plan.price_yearly_usd || 69
        : plan.price_monthly_usd || 7
      : cycle === 'YEARLY'
        ? plan.price_yearly || 4999
        : plan.price_monthly || 499;

  return (
    <div className="min-h-screen bg-[#0B1120] text-slate-100">
      <Navbar />
      <main className="mx-auto max-w-5xl px-5 py-10">
        {/* Top bar */}
        <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-800 pb-5">
          <div>
            <div className="text-xs font-semibold uppercase tracking-wider text-emerald-400">
              Single-Store Billing Portal
            </div>
            <h1 className="mt-1 text-2xl font-bold text-white">
              {subData?.tenant?.name || 'Your Store Workspace'}
            </h1>
          </div>
          <div className="flex items-center gap-2">
            <button
              onClick={() => fetchSubscription(token)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 px-3 py-2 text-xs font-semibold text-slate-200 hover:border-slate-500"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Refresh
            </button>
            <button
              onClick={handleLogout}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 px-3 py-2 text-xs font-semibold text-slate-300 hover:border-red-500/50 hover:text-red-300"
            >
              <LogOut className="h-3.5 w-3.5" />
              Sign Out
            </button>
          </div>
        </div>

        {notice.text && (
          <div
            className={`mt-5 rounded-lg border px-4 py-3 text-xs font-medium ${
              notice.type === 'ok'
                ? 'border-emerald-500/30 bg-emerald-950/40 text-emerald-300'
                : 'border-red-500/30 bg-red-950/40 text-red-300'
            }`}
          >
            {notice.text}
          </div>
        )}

        {sub.is_locked && (
          <div className="mt-5 flex items-start gap-3 rounded-xl border border-red-500/40 bg-red-950/40 p-4 text-sm text-red-200">
            <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0 text-red-400" />
            <div>
              <strong>Workspace Paused:</strong> Your trial or subscription has expired. All store data is 100% safe — complete payment below to unlock billing immediately.
            </div>
          </div>
        )}

        {/* KPIs */}
        <div className="mt-6 grid gap-4 sm:grid-cols-4">
          <div className="rounded-xl border border-slate-800 bg-[#111827] p-4">
            <div className="text-[11px] font-medium text-slate-400">Active Plan</div>
            <div className="mt-1 text-lg font-bold text-white">{plan.name || 'Retail POS'}</div>
            <div className="text-[11px] text-slate-400">1 Single Store</div>
          </div>
          <div className="rounded-xl border border-slate-800 bg-[#111827] p-4">
            <div className="text-[11px] font-medium text-slate-400">Status</div>
            <div className={`mt-1 text-lg font-bold ${sub.is_locked ? 'text-red-400' : 'text-emerald-400'}`}>
              {sub.status || '—'}
            </div>
            <div className="text-[11px] text-slate-400">
              {sub.days_left !== null && sub.days_left !== undefined ? `${Math.max(0, sub.days_left)} days left` : 'Active'}
            </div>
          </div>
          <div className="rounded-xl border border-slate-800 bg-[#111827] p-4">
            <div className="text-[11px] font-medium text-slate-400">Billing Counters</div>
            <div className="mt-1 text-lg font-bold tabular-nums text-white">
              {usage.active_counters ?? 1} / {plan.max_counters || 5}
            </div>
            <div className="text-[11px] text-slate-400">PCs bound to store</div>
          </div>
          <div className="rounded-xl border border-slate-800 bg-[#111827] p-4">
            <div className="text-[11px] font-medium text-slate-400">Team Members</div>
            <div className="mt-1 text-lg font-bold tabular-nums text-white">
              {usage.active_staff ?? 1} / ∞
            </div>
            <div className="text-[11px] text-slate-400">Unlimited staff accounts</div>
          </div>
        </div>

        {/* Section tabs */}
        <div className="mt-7 flex gap-6 border-b border-slate-800 text-sm font-semibold">
          {[
            ['billing', 'Pay / Renew Plan'],
            ['invoices', `Invoices (${invoices.length})`],
            ['support', `Support Tickets (${tickets.length})`],
          ].map(([k, lbl]) => (
            <button
              key={k}
              onClick={() => setTab(k)}
              className={`border-b-2 pb-3 ${
                tab === k ? 'border-emerald-500 text-white' : 'border-transparent text-slate-400 hover:text-slate-200'
              }`}
            >
              {lbl}
            </button>
          ))}
        </div>

        {tab === 'billing' && (
          <div className="mt-6 space-y-6">
            {/* Cycle & Currency selector */}
            <div className="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-slate-800 bg-[#111827] p-5">
              <div>
                <div className="text-xs text-slate-400">Payable Amount ({plan.name || 'Retail POS'})</div>
                <div className="mt-1 text-3xl font-bold tabular-nums text-white">
                  {fmtMoney(payable, currency)}{' '}
                  <span className="text-sm font-normal text-slate-400">
                    / {cycle === 'YEARLY' ? 'year' : 'month'}
                  </span>
                </div>
              </div>
              <div className="flex flex-wrap gap-2">
                <div className="inline-flex rounded-lg border border-slate-800 bg-[#0B1120] p-1 text-xs font-semibold">
                  <button
                    onClick={() => setCurrency('INR')}
                    className={`rounded-md px-3 py-1.5 ${currency === 'INR' ? 'bg-slate-800 text-white' : 'text-slate-400'}`}
                  >
                    India (₹ INR)
                  </button>
                  <button
                    onClick={() => setCurrency('USD')}
                    className={`rounded-md px-3 py-1.5 ${currency === 'USD' ? 'bg-slate-800 text-white' : 'text-slate-400'}`}
                  >
                    International ($ USD)
                  </button>
                </div>
                <div className="inline-flex rounded-lg border border-slate-800 bg-[#0B1120] p-1 text-xs font-semibold">
                  <button
                    onClick={() => setCycle('MONTHLY')}
                    className={`rounded-md px-3 py-1.5 ${cycle === 'MONTHLY' ? 'bg-emerald-600 text-white' : 'text-slate-400'}`}
                  >
                    Monthly
                  </button>
                  <button
                    onClick={() => setCycle('YEARLY')}
                    className={`rounded-md px-3 py-1.5 ${cycle === 'YEARLY' ? 'bg-emerald-600 text-white' : 'text-slate-400'}`}
                  >
                    Yearly
                  </button>
                </div>
              </div>
            </div>

            {/* 3 Payment Gateways */}
            <div className="grid gap-5 md:grid-cols-2">
              {/* India: Razorpay */}
              <div className="flex flex-col justify-between rounded-xl border border-slate-800 bg-[#111827] p-6">
                <div>
                  <div className="flex items-center justify-between">
                    <span className="inline-flex items-center gap-2 text-sm font-semibold text-white">
                      <CreditCard className="h-4 w-4 text-emerald-400" />
                      Razorpay (India · ₹ INR)
                    </span>
                    <span
                      className={`rounded px-2 py-0.5 text-[10px] font-semibold ${
                        gw.razorpay?.enabled
                          ? 'bg-emerald-500/15 text-emerald-400'
                          : 'bg-slate-800 text-slate-400'
                      }`}
                    >
                      {gw.razorpay?.enabled ? 'Instant Activation' : 'Keys Pending'}
                    </span>
                  </div>
                  <p className="mt-2 text-xs leading-relaxed text-slate-400">
                    Pay instantly using UPI (GPay, PhonePe, Paytm), RuPay, Visa/Mastercard, or Indian Netbanking. Workspace unlocks automatically.
                  </p>
                </div>
                <button
                  type="button"
                  disabled={busy || !gw.razorpay?.enabled || currency !== 'INR'}
                  onClick={handlePayRazorpay}
                  className="mt-5 w-full rounded-lg bg-emerald-600 py-2.5 text-xs font-semibold text-white hover:bg-emerald-500 disabled:cursor-not-allowed disabled:bg-slate-800 disabled:text-slate-500"
                >
                  {currency !== 'INR'
                    ? 'Switch to ₹ INR for Razorpay'
                    : gw.razorpay?.enabled
                      ? `Pay ${fmtMoney(payable, 'INR')} with Razorpay`
                      : 'Razorpay not configured yet'}
                </button>
              </div>

              {/* International: Stripe */}
              <div className="flex flex-col justify-between rounded-xl border border-slate-800 bg-[#111827] p-6">
                <div>
                  <div className="flex items-center justify-between">
                    <span className="inline-flex items-center gap-2 text-sm font-semibold text-white">
                      <Globe className="h-4 w-4 text-sky-400" />
                      Stripe (International · USD / INR)
                    </span>
                    <span
                      className={`rounded px-2 py-0.5 text-[10px] font-semibold ${
                        gw.stripe?.enabled ? 'bg-sky-500/15 text-sky-400' : 'bg-slate-800 text-slate-400'
                      }`}
                    >
                      {gw.stripe?.enabled ? 'Instant Activation' : 'Keys Pending'}
                    </span>
                  </div>
                  <p className="mt-2 text-xs leading-relaxed text-slate-400">
                    For international customers worldwide. Supports Visa, Mastercard, American Express, Apple Pay &amp; Google Pay.
                  </p>
                </div>
                <button
                  type="button"
                  disabled={busy || !gw.stripe?.enabled}
                  onClick={handlePayStripe}
                  className="mt-5 w-full rounded-lg bg-sky-600 py-2.5 text-xs font-semibold text-white hover:bg-sky-500 disabled:cursor-not-allowed disabled:bg-slate-800 disabled:text-slate-500"
                >
                  {gw.stripe?.enabled
                    ? `Pay ${fmtMoney(payable, currency)} with Stripe`
                    : 'Stripe not configured yet'}
                </button>
              </div>
            </div>

            {/* Direct Manual UPI / Bank Transfer */}
            <div className="rounded-xl border border-slate-800 bg-[#111827] p-6">
              <div className="flex items-center gap-2 text-sm font-semibold text-white">
                <Landmark className="h-4 w-4 text-amber-400" />
                Direct UPI / Bank Transfer (0% Gateway Fee · Manual Approval)
              </div>
              <p className="mt-1.5 text-xs text-slate-400">
                {manual.instructions ||
                  'Transfer directly to our UPI ID or Bank Account and enter your 12-digit UTR / Reference number below.'}
              </p>

              {(manual.company_upi_id || manual.bank_account_number) && (
                <div className="mt-4 grid gap-3 rounded-lg border border-slate-800 bg-[#0B1120] p-4 text-xs sm:grid-cols-2">
                  {manual.company_upi_id && (
                    <div>
                      <span className="text-slate-400">Official UPI ID:</span>
                      <div className="mt-0.5 font-mono text-sm font-semibold text-emerald-400">
                        {manual.company_upi_id}
                      </div>
                    </div>
                  )}
                  {manual.bank_account_number && (
                    <div>
                      <span className="text-slate-400">Bank Transfer (NEFT / IMPS):</span>
                      <div className="mt-0.5 text-slate-200">
                        {manual.bank_account_name} · {manual.bank_name}
                        <br />
                        A/C: <span className="font-mono font-semibold">{manual.bank_account_number}</span> · IFSC:{' '}
                        <span className="font-mono font-semibold">{manual.bank_ifsc}</span>
                      </div>
                    </div>
                  )}
                </div>
              )}

              <form onSubmit={handleManualUtr} className="mt-4 grid gap-3 sm:grid-cols-4">
                <select
                  value={utrMethod}
                  onChange={(e) => setUtrMethod(e.target.value)}
                  className={inputCls}
                >
                  <option value="MANUAL_UPI">Direct UPI</option>
                  <option value="MANUAL_BANK">Bank Transfer (NEFT/IMPS)</option>
                </select>
                <input
                  required
                  minLength={4}
                  value={utrRef}
                  onChange={(e) => setUtrRef(e.target.value)}
                  placeholder="UTR / Transaction Ref *"
                  className={inputCls}
                />
                <input
                  value={utrNotes}
                  onChange={(e) => setUtrNotes(e.target.value)}
                  placeholder="Optional note (e.g. GPay name)"
                  className={inputCls}
                />
                <button
                  type="submit"
                  disabled={busy}
                  className="rounded-lg border border-emerald-500/40 bg-emerald-600/20 px-4 py-2.5 text-xs font-semibold text-emerald-300 hover:bg-emerald-600 hover:text-white"
                >
                  Submit UTR Proof
                </button>
              </form>
            </div>
          </div>
        )}

        {tab === 'invoices' && (
          <div className="mt-6 overflow-x-auto rounded-xl border border-slate-800">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 bg-[#111827] text-slate-400">
                <tr>
                  <th className="px-4 py-3">Invoice #</th>
                  <th className="px-4 py-3">Date</th>
                  <th className="px-4 py-3">Plan &amp; Cycle</th>
                  <th className="px-4 py-3">Method</th>
                  <th className="px-4 py-3 text-right">Amount</th>
                  <th className="px-4 py-3">Status</th>
                  <th className="px-4 py-3 text-right">Receipt</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800 bg-[#0F172A]">
                {invoices.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="px-4 py-8 text-center text-slate-500">
                      No billing invoices yet.
                    </td>
                  </tr>
                ) : (
                  invoices.map((inv) => (
                    <tr key={inv.id}>
                      <td className="px-4 py-3 font-mono font-semibold text-white">{inv.invoice_number}</td>
                      <td className="px-4 py-3 text-slate-400">{String(inv.created_at || '').slice(0, 10)}</td>
                      <td className="px-4 py-3 text-slate-200">
                        {inv.plan_name} ({inv.billing_cycle})
                      </td>
                      <td className="px-4 py-3 text-slate-400">{inv.gateway_label || inv.gateway}</td>
                      <td className="px-4 py-3 text-right font-semibold tabular-nums text-white">
                        {fmtMoney(inv.amount, inv.currency)}
                      </td>
                      <td className="px-4 py-3">
                        <span
                          className={`rounded px-2 py-0.5 text-[10px] font-semibold ${
                            inv.status === 'PAID'
                              ? 'bg-emerald-500/15 text-emerald-400'
                              : inv.status === 'AWAITING_APPROVAL'
                                ? 'bg-amber-500/15 text-amber-300'
                                : 'bg-slate-800 text-slate-400'
                          }`}
                        >
                          {inv.status}
                        </span>
                      </td>
                      <td className="px-4 py-3 text-right">
                        <button
                          onClick={() => openReceiptHtml(`/saas/my-subscription/invoices/${inv.id}/receipt/`, token)}
                          className="inline-flex items-center gap-1 text-emerald-400 hover:underline"
                        >
                          <FileText className="h-3.5 w-3.5" />
                          View
                        </button>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        )}

        {tab === 'support' && (
          <div className="mt-6 grid gap-6 lg:grid-cols-12">
            <form onSubmit={handleCreateTicket} className="space-y-3 rounded-xl border border-slate-800 bg-[#111827] p-5 lg:col-span-5">
              <div className="flex items-center gap-2 text-sm font-semibold text-white">
                <MessageSquare className="h-4 w-4 text-emerald-400" />
                Open Support Ticket
              </div>
              <input
                required
                value={tSubj}
                onChange={(e) => setTSubj(e.target.value)}
                placeholder="Subject (e.g. Thermal printer setup / Billing)"
                className={inputCls}
              />
              <select value={tCat} onChange={(e) => setTCat(e.target.value)} className={inputCls}>
                <option value="BILLING">Billing &amp; Plan</option>
                <option value="HARDWARE">Printer / Scanner Hardware</option>
                <option value="TECHNICAL">Technical Issue</option>
                <option value="ACCOUNT">Account &amp; Access</option>
              </select>
              <textarea
                required
                rows={4}
                value={tBody}
                onChange={(e) => setTBody(e.target.value)}
                placeholder="Describe your question or issue..."
                className={inputCls}
              />
              <button
                type="submit"
                disabled={busy}
                className="w-full rounded-lg bg-emerald-600 py-2.5 text-xs font-semibold text-white hover:bg-emerald-500"
              >
                Submit Ticket
              </button>
            </form>

            <div className="space-y-3 lg:col-span-7">
              {tickets.length === 0 ? (
                <div className="rounded-xl border border-slate-800 bg-[#111827] p-8 text-center text-xs text-slate-500">
                  No support tickets yet.
                </div>
              ) : (
                tickets.map((t) => (
                  <div key={t.id} className="rounded-xl border border-slate-800 bg-[#111827] p-4">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-xs text-emerald-400">{t.ticket_number}</span>
                      <span className="rounded bg-slate-800 px-2 py-0.5 text-[10px] font-semibold text-slate-300">
                        {t.status}
                      </span>
                    </div>
                    <div className="mt-1 text-sm font-semibold text-white">{t.subject}</div>
                    <div className="mt-1 text-xs text-slate-400">
                      {t.category} · Updated {String(t.last_reply_at || t.created_at || '').slice(0, 16).replace('T', ' ')}
                    </div>
                  </div>
                ))
              )}
            </div>
          </div>
        )}
      </main>
    </div>
  );
}

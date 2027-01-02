import React, { useEffect, useState } from 'react';
import { useSearchParams, Link } from 'react-router-dom';
import {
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
  const [tab, setTab] = useState('billing');

  const [utrRef, setUtrRef] = useState('');
  const [utrMethod, setUtrMethod] = useState('MANUAL_UPI');
  const [utrNotes, setUtrNotes] = useState('');
  const [notice, setNotice] = useState({ type: '', text: '' });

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

  useEffect(() => {
    const sid = params.get('stripe_session_id');
    if (sid && token) {
      apiRequest('/saas/my-subscription/stripe/verify/', {
        method: 'POST',
        token,
        body: { session_id: sid },
      })
        .then((r) => {
          setNotice({ type: 'ok', text: r.message || 'Stripe payment verified and plan activated.' });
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
        description: `${order.plan_name || 'Single-Store Retail POS'} (${order.billing_cycle})`,
        order_id: order.order_id,
        prefill: order.prefill || {},
        theme: { color: '#15803D' },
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
            setNotice({ type: 'ok', text: ver.message || 'Payment verified. Workspace is active.' });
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
      setNotice({ type: 'ok', text: res.message || 'Payment reference submitted for verification.' });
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
      setNotice({ type: 'ok', text: 'Support ticket created.' });
      fetchTickets(token);
    } catch (ex) {
      setNotice({ type: 'error', text: ex.message });
    } finally {
      setBusy(false);
    }
  }

  const inputCls =
    'h-10 w-full rounded-lg border border-[#1F1B16]/16 bg-[#FDFBF7] px-3 text-[14px] text-[#1F1B16] placeholder-[#7B7266] transition-colors focus:border-[#15803D] focus:outline-none';

  if (!token) {
    return (
      <div className="min-h-screen bg-[#F7F4EE] text-[#1F1B16]">
        <Navbar />
        <main className="mx-auto max-w-[440px] px-6 py-16">
          <div className="enter-rise rounded-2xl border border-[#1F1B16]/12 bg-[#FDFBF7] p-8 shadow-[0_8px_24px_rgba(31,27,22,0.05)]">
            <h1 className="font-display text-[28px] font-normal text-[#1F1B16]">
              Store billing portal
            </h1>
            <p className="mt-1.5 text-[13.5px] text-[#5E554A]">
              Sign in with your store owner email or mobile to pay, renew, or download invoices.
            </p>
            {loginErr && (
              <div className="mt-4 rounded-lg border border-[#DC2626]/25 bg-[#FEF2F2] px-3 py-2 text-[13px] text-[#B91C1C]">
                {loginErr}
              </div>
            )}
            <form onSubmit={handleLogin} className="mt-6 space-y-4">
              <div>
                <label className="mb-1 block text-[12.5px] font-medium text-[#5E554A]">Email or mobile</label>
                <input
                  required
                  value={loginEmail}
                  onChange={(e) => setLoginEmail(e.target.value)}
                  placeholder="owner@yourstore.com"
                  className={inputCls}
                />
              </div>
              <div>
                <label className="mb-1 block text-[12.5px] font-medium text-[#5E554A]">Password</label>
                <input
                  type="password"
                  required
                  value={loginPass}
                  onChange={(e) => setLoginPass(e.target.value)}
                  className={inputCls}
                />
              </div>
              <button
                type="submit"
                disabled={busy}
                className="btn-tactile h-11 w-full rounded-lg bg-[#1F1B16] text-[14px] font-medium text-[#FDFBF7] hover:bg-[#332D25] disabled:opacity-50"
              >
                {busy ? 'Signing in…' : 'Sign in to billing'}
              </button>
            </form>
            <p className="mt-5 text-center text-[13px] text-[#5E554A]">
              New store?{' '}
              <Link to="/signup" className="font-medium text-[#15803D] hover:underline">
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
    <div className="min-h-screen bg-[#F7F4EE] text-[#1F1B16]">
      <Navbar />
      <main className="mx-auto max-w-[1040px] px-6 py-10">
        <div className="flex flex-wrap items-center justify-between gap-4 border-b border-[#1F1B16]/[0.09] pb-5">
          <div>
            <div className="text-[12.5px] font-medium text-[#15803D]">Single-store billing</div>
            <h1 className="font-display mt-1 text-[30px] font-normal text-[#1F1B16]">
              {subData?.tenant?.name || 'Store workspace'}
            </h1>
          </div>
          <div className="flex items-center gap-2">
            <button
              onClick={() => fetchSubscription(token)}
              className="btn-tactile inline-flex h-9 items-center gap-1.5 rounded-lg border border-[#1F1B16]/14 bg-[#FDFBF7] px-3.5 text-[13px] font-medium text-[#1F1B16]"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${busy ? 'animate-spin' : ''}`} strokeWidth={1.5} />
              Refresh
            </button>
            <button
              onClick={handleLogout}
              className="btn-tactile inline-flex h-9 items-center gap-1.5 rounded-lg border border-[#1F1B16]/14 bg-[#FDFBF7] px-3.5 text-[13px] font-medium text-[#5E554A] hover:text-[#DC2626]"
            >
              <LogOut className="h-3.5 w-3.5" strokeWidth={1.5} />
              Sign out
            </button>
          </div>
        </div>

        {notice.text && (
          <div
            className={`mt-5 rounded-xl border px-4 py-3 text-[13px] font-medium ${
              notice.type === 'ok'
                ? 'border-[#15803D]/25 bg-[#ECFDF5] text-[#166534]'
                : 'border-[#DC2626]/25 bg-[#FEF2F2] text-[#B91C1C]'
            }`}
          >
            {notice.text}
          </div>
        )}

        {sub.is_locked && (
          <div className="mt-5 flex items-start gap-3 rounded-xl border border-[#DC2626]/30 bg-[#FEF2F2] p-4 text-[13.5px] text-[#991B1B]">
            <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0 text-[#DC2626]" strokeWidth={1.5} />
            <div>
              <strong className="font-medium">Workspace paused.</strong> Your trial or subscription has expired. All store data remains safe — renew below to restore access immediately.
            </div>
          </div>
        )}

        {/* Quiet 4-stat bar */}
        <div className="mt-6 grid gap-4 sm:grid-cols-4">
          {[
            ['Plan', plan.name || 'Retail POS', '1 single store'],
            ['Status', sub.status || '—', sub.days_left != null ? `${Math.max(0, sub.days_left)} days remaining` : 'Active', sub.is_locked ? 'text-[#DC2626]' : 'text-[#15803D]'],
            ['Billing PCs', `${usage.active_counters ?? 1} / ${plan.max_counters || 5}`, 'Active counter seats'],
            ['Team accounts', `${usage.active_staff ?? 1} / ∞`, 'Unlimited staff'],
          ].map(([lbl, val, meta, col]) => (
            <div key={lbl} className="rounded-xl border border-[#1F1B16]/10 bg-[#FDFBF7] p-4">
              <div className="text-[12px] text-[#7B7266]">{lbl}</div>
              <div className={`font-mono-num mt-1.5 text-[22px] font-medium ${col || 'text-[#1F1B16]'}`}>{val}</div>
              <div className="mt-0.5 text-[12px] text-[#5E554A]">{meta}</div>
            </div>
          ))}
        </div>

        {/* Tabs */}
        <div className="mt-8 flex gap-7 border-b border-[#1F1B16]/[0.09] text-[14px] font-medium">
          {[
            ['billing', 'Pay or renew'],
            ['invoices', `Invoices (${invoices.length})`],
            ['support', `Support (${tickets.length})`],
          ].map(([k, lbl]) => (
            <button
              key={k}
              onClick={() => setTab(k)}
              className={`border-b-2 pb-3 transition-colors ${
                tab === k ? 'border-[#1F1B16] text-[#1F1B16]' : 'border-transparent text-[#7B7266] hover:text-[#1F1B16]'
              }`}
            >
              {lbl}
            </button>
          ))}
        </div>

        {tab === 'billing' && (
          <div className="mt-6 space-y-6">
            <div className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-[#1F1B16]/10 bg-[#FDFBF7] p-6">
              <div>
                <div className="text-[12.5px] text-[#5E554A]">Payable total · {plan.name || 'Retail POS'}</div>
                <div className="font-mono-num mt-1 text-[34px] font-medium leading-none text-[#1F1B16]">
                  {fmtMoney(payable, currency)}{' '}
                  <span className="font-sans text-[14px] font-normal text-[#5E554A]">
                    / {cycle === 'YEARLY' ? 'year' : 'month'}
                  </span>
                </div>
              </div>
              <div className="flex flex-wrap gap-2.5">
                <div className="relative grid grid-cols-2 rounded-lg border border-[#1F1B16]/12 bg-[#F7F4EE] p-1 text-[12.5px] font-medium">
                  <span
                    className="pointer-events-none absolute bottom-1 top-1 w-[calc(50%-4px)] rounded-md bg-[#FDFBF7] shadow-[0_1px_2px_rgba(0,0,0,0.08)] transition-transform duration-200 ease-[cubic-bezier(0.22,1,0.36,1)]"
                    style={{ transform: currency === 'INR' ? 'translateX(4px)' : 'translateX(calc(100% + 4px))' }}
                  />
                  <button type="button" onClick={() => setCurrency('INR')} className="relative z-10 px-3 py-1.5">India (₹)</button>
                  <button type="button" onClick={() => setCurrency('USD')} className="relative z-10 px-3 py-1.5">Global ($)</button>
                </div>
                <div className="relative grid grid-cols-2 rounded-lg border border-[#1F1B16]/12 bg-[#F7F4EE] p-1 text-[12.5px] font-medium">
                  <span
                    className="pointer-events-none absolute bottom-1 top-1 w-[calc(50%-4px)] rounded-md bg-[#1F1B16] transition-transform duration-200 ease-[cubic-bezier(0.22,1,0.36,1)]"
                    style={{ transform: cycle === 'MONTHLY' ? 'translateX(4px)' : 'translateX(calc(100% + 4px))' }}
                  />
                  <button type="button" onClick={() => setCycle('MONTHLY')} className={`relative z-10 px-3 py-1.5 ${cycle === 'MONTHLY' ? 'text-[#FDFBF7]' : 'text-[#5E554A]'}`}>Monthly</button>
                  <button type="button" onClick={() => setCycle('YEARLY')} className={`relative z-10 px-3 py-1.5 ${cycle === 'YEARLY' ? 'text-[#FDFBF7]' : 'text-[#5E554A]'}`}>Yearly</button>
                </div>
              </div>
            </div>

            <div className="grid gap-5 md:grid-cols-2">
              <div className="flex flex-col justify-between rounded-2xl border border-[#1F1B16]/10 bg-[#FDFBF7] p-6">
                <div>
                  <div className="flex items-center justify-between">
                    <span className="inline-flex items-center gap-2 text-[15px] font-medium text-[#1F1B16]">
                      <CreditCard className="h-4 w-4 text-[#5E554A]" strokeWidth={1.5} />
                      Razorpay (India · ₹ INR)
                    </span>
                    <span className="font-mono-num text-[11.5px] text-[#7B7266]">
                      {gw.razorpay?.enabled ? 'Instant' : 'Pending keys'}
                    </span>
                  </div>
                  <p className="mt-2 text-[13.5px] leading-relaxed text-[#5E554A]">
                    UPI (GPay, PhonePe, Paytm), RuPay, Visa/Mastercard, and Indian Netbanking with immediate activation.
                  </p>
                </div>
                <button
                  type="button"
                  disabled={busy || !gw.razorpay?.enabled || currency !== 'INR'}
                  onClick={handlePayRazorpay}
                  className="btn-tactile mt-6 h-10 w-full rounded-lg bg-[#1F1B16] text-[13.5px] font-medium text-[#FDFBF7] hover:bg-[#332D25] disabled:cursor-not-allowed disabled:bg-[#EFE9DF] disabled:text-[#7B7266]"
                >
                  {currency !== 'INR'
                    ? 'Switch to ₹ INR for Razorpay'
                    : gw.razorpay?.enabled
                      ? `Pay ${fmtMoney(payable, 'INR')} via Razorpay`
                      : 'Razorpay not configured yet'}
                </button>
              </div>

              <div className="flex flex-col justify-between rounded-2xl border border-[#1F1B16]/10 bg-[#FDFBF7] p-6">
                <div>
                  <div className="flex items-center justify-between">
                    <span className="inline-flex items-center gap-2 text-[15px] font-medium text-[#1F1B16]">
                      <Globe className="h-4 w-4 text-[#5E554A]" strokeWidth={1.5} />
                      Stripe (International · USD / INR)
                    </span>
                    <span className="font-mono-num text-[11.5px] text-[#7B7266]">
                      {gw.stripe?.enabled ? 'Instant' : 'Pending keys'}
                    </span>
                  </div>
                  <p className="mt-2 text-[13.5px] leading-relaxed text-[#5E554A]">
                    International Visa, Mastercard, American Express, Apple Pay, and Google Pay checkout.
                  </p>
                </div>
                <button
                  type="button"
                  disabled={busy || !gw.stripe?.enabled}
                  onClick={handlePayStripe}
                  className="btn-tactile mt-6 h-10 w-full rounded-lg bg-[#15803D] text-[13.5px] font-medium text-[#FDFBF7] hover:bg-[#166534] disabled:cursor-not-allowed disabled:bg-[#EFE9DF] disabled:text-[#7B7266]"
                >
                  {gw.stripe?.enabled
                    ? `Pay ${fmtMoney(payable, currency)} via Stripe`
                    : 'Stripe not configured yet'}
                </button>
              </div>
            </div>

            <div className="rounded-2xl border border-[#1F1B16]/10 bg-[#FDFBF7] p-6">
              <div className="flex items-center gap-2 text-[15px] font-medium text-[#1F1B16]">
                <Landmark className="h-4 w-4 text-[#5E554A]" strokeWidth={1.5} />
                Direct UPI or bank transfer (0% fee)
              </div>
              <p className="mt-1.5 text-[13.5px] text-[#5E554A]">
                {manual.instructions || 'Transfer directly to our UPI ID or bank account and enter your UTR reference below.'}
              </p>

              {(manual.company_upi_id || manual.bank_account_number) && (
                <div className="mt-4 grid gap-4 rounded-xl border border-[#1F1B16]/10 bg-[#F7F4EE] p-4 text-[13px] sm:grid-cols-2">
                  {manual.company_upi_id && (
                    <div>
                      <div className="text-[12px] text-[#7B7266]">Official UPI ID</div>
                      <div className="font-mono-num mt-0.5 text-[15px] font-medium text-[#15803D]">
                        {manual.company_upi_id}
                      </div>
                    </div>
                  )}
                  {manual.bank_account_number && (
                    <div>
                      <div className="text-[12px] text-[#7B7266]">Bank account</div>
                      <div className="mt-0.5 text-[#1F1B16]">
                        {manual.bank_account_name} · {manual.bank_name}
                        <div className="font-mono-num text-[12.5px] text-[#5E554A]">
                          A/C {manual.bank_account_number} · IFSC {manual.bank_ifsc}
                        </div>
                      </div>
                    </div>
                  )}
                </div>
              )}

              <form onSubmit={handleManualUtr} className="mt-4 grid gap-3 sm:grid-cols-4">
                <select value={utrMethod} onChange={(e) => setUtrMethod(e.target.value)} className={inputCls}>
                  <option value="MANUAL_UPI">Direct UPI</option>
                  <option value="MANUAL_BANK">Bank NEFT / IMPS</option>
                </select>
                <input required minLength={4} value={utrRef} onChange={(e) => setUtrRef(e.target.value)} placeholder="UTR / reference" className={inputCls} />
                <input value={utrNotes} onChange={(e) => setUtrNotes(e.target.value)} placeholder="Note (optional)" className={inputCls} />
                <button type="submit" disabled={busy} className="btn-tactile h-10 rounded-lg border border-[#1F1B16]/20 bg-[#F7F4EE] px-4 text-[13px] font-medium text-[#1F1B16] hover:bg-[#EFE9DF]">
                  Submit UTR proof
                </button>
              </form>
            </div>
          </div>
        )}

        {tab === 'invoices' && (
          <div className="mt-6 overflow-x-auto rounded-2xl border border-[#1F1B16]/10 bg-[#FDFBF7]">
            <table className="w-full text-left text-[13px]">
              <thead className="border-b border-[#1F1B16]/[0.08] bg-[#F7F4EE] text-[#5E554A]">
                <tr>
                  <th className="px-4 py-3 font-medium">Invoice</th>
                  <th className="px-4 py-3 font-medium">Date</th>
                  <th className="px-4 py-3 font-medium">Plan</th>
                  <th className="px-4 py-3 font-medium">Method</th>
                  <th className="px-4 py-3 text-right font-medium">Amount</th>
                  <th className="px-4 py-3 font-medium">Status</th>
                  <th className="px-4 py-3 text-right font-medium">Receipt</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#1F1B16]/[0.07]">
                {invoices.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="px-4 py-10 text-center text-[#7B7266]">No invoices recorded yet.</td>
                  </tr>
                ) : (
                  invoices.map((inv) => (
                    <tr key={inv.id} className="hover:bg-[#F7F4EE]/60">
                      <td className="font-mono-num px-4 py-3 font-medium text-[#1F1B16]">{inv.invoice_number}</td>
                      <td className="font-mono-num px-4 py-3 text-[#5E554A]">{String(inv.created_at || '').slice(0, 10)}</td>
                      <td className="px-4 py-3 text-[#1F1B16]">{inv.plan_name} ({inv.billing_cycle})</td>
                      <td className="px-4 py-3 text-[#5E554A]">{inv.gateway_label || inv.gateway}</td>
                      <td className="font-mono-num px-4 py-3 text-right font-medium text-[#1F1B16]">{fmtMoney(inv.amount, inv.currency)}</td>
                      <td className="font-mono-num px-4 py-3 text-[12px] text-[#5E554A]">{inv.status}</td>
                      <td className="px-4 py-3 text-right">
                        <button
                          onClick={() => openReceiptHtml(`/saas/my-subscription/invoices/${inv.id}/receipt/`, token)}
                          className="inline-flex items-center gap-1 text-[#15803D] hover:underline"
                        >
                          <FileText className="h-3.5 w-3.5" strokeWidth={1.5} />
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
            <form onSubmit={handleCreateTicket} className="space-y-3 rounded-2xl border border-[#1F1B16]/10 bg-[#FDFBF7] p-6 lg:col-span-5">
              <div className="flex items-center gap-2 text-[15px] font-medium text-[#1F1B16]">
                <MessageSquare className="h-4 w-4 text-[#5E554A]" strokeWidth={1.5} />
                Open support ticket
              </div>
              <input required value={tSubj} onChange={(e) => setTSubj(e.target.value)} placeholder="Subject" className={inputCls} />
              <select value={tCat} onChange={(e) => setTCat(e.target.value)} className={inputCls}>
                <option value="BILLING">Billing &amp; plan</option>
                <option value="HARDWARE">Printer / scanner hardware</option>
                <option value="TECHNICAL">Technical issue</option>
                <option value="ACCOUNT">Account &amp; access</option>
              </select>
              <textarea
                required
                rows={4}
                value={tBody}
                onChange={(e) => setTBody(e.target.value)}
                placeholder="Describe the issue"
                className="w-full rounded-lg border border-[#1F1B16]/16 bg-[#FDFBF7] p-3 text-[14px] text-[#1F1B16] placeholder-[#7B7266] focus:border-[#15803D] focus:outline-none"
              />
              <button type="submit" disabled={busy} className="btn-tactile h-10 w-full rounded-lg bg-[#1F1B16] text-[13.5px] font-medium text-[#FDFBF7]">
                Submit ticket
              </button>
            </form>

            <div className="space-y-3 lg:col-span-7">
              {tickets.length === 0 ? (
                <div className="rounded-2xl border border-[#1F1B16]/10 bg-[#FDFBF7] p-10 text-center text-[13px] text-[#7B7266]">
                  No support tickets yet.
                </div>
              ) : (
                tickets.map((t) => (
                  <div key={t.id} className="rounded-xl border border-[#1F1B16]/10 bg-[#FDFBF7] p-4">
                    <div className="flex items-center justify-between text-[12px]">
                      <span className="font-mono-num text-[#15803D]">{t.ticket_number}</span>
                      <span className="font-mono-num text-[#7B7266]">{t.status}</span>
                    </div>
                    <div className="mt-1 text-[15px] font-medium text-[#1F1B16]">{t.subject}</div>
                    <div className="mt-1 text-[12px] text-[#5E554A]">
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

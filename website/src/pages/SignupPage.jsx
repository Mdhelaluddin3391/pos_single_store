import React, { useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { CheckCircle2, Mail, ArrowRight, Download } from 'lucide-react';
import Navbar from '../components/Navbar';
import { apiRequest, BILLING_TOKEN_KEY } from '../lib/api';

const BUSINESS_TYPES = [
  ['GENERAL_GROCERY', 'Grocery / Kirana Store'],
  ['SUPERMARKET', 'Supermarket / Mart'],
  ['CLOTHING_APPAREL', 'Apparel / Garments / Footwear'],
  ['PHARMACY', 'Pharmacy / Medical Store'],
  ['ELECTRONICS', 'Electronics / Mobile / Hardware'],
];

export default function SignupPage() {
  const [params] = useSearchParams();
  const [step, setStep] = useState(1); // 1: Email OTP, 2: Store details, 3: Created!
  const [email, setEmail] = useState('');
  const [otp, setOtp] = useState('');
  const [otpSent, setOtpSent] = useState(false);
  const [debugOtp, setDebugOtp] = useState('');
  const [emailToken, setEmailToken] = useState('');

  const [form, setForm] = useState({
    business_name: '',
    owner_name: '',
    phone: '',
    password: '',
    business_type: 'GENERAL_GROCERY',
    city: '',
    state: '',
    pincode: '',
    gstin: '',
    country: params.get('currency') === 'USD' ? 'United States' : 'India',
    currency: params.get('currency') === 'USD' ? 'USD' : 'INR',
    billing_cycle: params.get('cycle') === 'YEARLY' ? 'YEARLY' : 'MONTHLY',
    terms_accepted: true,
  });

  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState('');
  const [created, setCreated] = useState(null);

  async function handleSendOtp(e) {
    e.preventDefault();
    setErr('');
    setLoading(true);
    try {
      const res = await apiRequest('/saas/signup/send-email-otp/', {
        method: 'POST',
        body: { email: email.trim().toLowerCase() },
      });
      setOtpSent(true);
      setDebugOtp(res.debug_otp || '');
    } catch (ex) {
      setErr(ex.message);
    } finally {
      setLoading(false);
    }
  }

  async function handleVerifyOtp(e) {
    e.preventDefault();
    setErr('');
    setLoading(true);
    try {
      const res = await apiRequest('/saas/signup/verify-email-otp/', {
        method: 'POST',
        body: { email: email.trim().toLowerCase(), otp: otp.trim() },
      });
      setEmailToken(res.email_verification_token);
      setStep(2);
    } catch (ex) {
      setErr(ex.message);
    } finally {
      setLoading(false);
    }
  }

  async function handleCreateWorkspace(e) {
    e.preventDefault();
    setErr('');
    setLoading(true);
    try {
      const res = await apiRequest('/saas/signup/', {
        method: 'POST',
        body: {
          ...form,
          email: email.trim().toLowerCase(),
          email_verification_token: emailToken,
          plan_code: 'OFFLINE_POS',
        },
      });
      if (res.access) {
        localStorage.setItem(BILLING_TOKEN_KEY, res.access);
      }
      setCreated(res);
      setStep(3);
    } catch (ex) {
      setErr(ex.message);
    } finally {
      setLoading(false);
    }
  }

  const inputCls =
    'w-full rounded-lg border border-slate-700 bg-[#0B1120] px-3.5 py-2.5 text-sm text-white placeholder-slate-500 focus:border-emerald-500 focus:outline-none';

  return (
    <div className="min-h-screen bg-[#0B1120] text-slate-100">
      <Navbar />
      <main className="mx-auto max-w-xl px-5 py-12">
        <div className="rounded-2xl border border-slate-800 bg-[#111827] p-7">
          {step < 3 && (
            <div className="mb-6 border-b border-slate-800 pb-5">
              <div className="text-xs font-semibold uppercase tracking-wider text-emerald-400">
                Step {step} of 2 · 30-Day Free Trial
              </div>
              <h1 className="mt-1.5 text-2xl font-bold text-white">
                {step === 1 ? 'Verify your owner email' : 'Configure your Single Store'}
              </h1>
              <p className="mt-1 text-xs text-slate-400">
                No credit card required. Instant single-store workspace with up to 5 billing counters.
              </p>
            </div>
          )}

          {err && (
            <div className="mb-4 rounded-lg border border-red-500/30 bg-red-950/50 px-3.5 py-2.5 text-xs font-medium text-red-300">
              {err}
            </div>
          )}

          {step === 1 && (
            <div className="space-y-4">
              <form onSubmit={handleSendOtp} className="space-y-3">
                <label className="block text-xs font-medium text-slate-300">Store Owner Email *</label>
                <div className="flex gap-2">
                  <input
                    type="email"
                    required
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    placeholder="owner@yourstore.com"
                    className={inputCls}
                  />
                  <button
                    type="submit"
                    disabled={loading}
                    className="inline-flex shrink-0 items-center gap-1.5 rounded-lg bg-emerald-600 px-4 py-2.5 text-xs font-semibold text-white hover:bg-emerald-500 disabled:opacity-60"
                  >
                    <Mail className="h-3.5 w-3.5" />
                    {otpSent ? 'Resend OTP' : 'Send OTP'}
                  </button>
                </div>
              </form>

              {otpSent && (
                <form onSubmit={handleVerifyOtp} className="space-y-3 border-t border-slate-800 pt-4">
                  {debugOtp && (
                    <div className="rounded-lg border border-amber-500/30 bg-amber-950/40 px-3 py-2 text-xs text-amber-200">
                      Dev OTP Code: <strong className="font-mono text-sm">{debugOtp}</strong>
                    </div>
                  )}
                  <label className="block text-xs font-medium text-slate-300">Enter 6-Digit Email OTP *</label>
                  <input
                    type="text"
                    required
                    maxLength={6}
                    value={otp}
                    onChange={(e) => setOtp(e.target.value.replace(/\D/g, ''))}
                    placeholder="6-digit code"
                    className={`${inputCls} font-mono tracking-widest`}
                  />
                  <button
                    type="submit"
                    disabled={loading || otp.length !== 6}
                    className="flex w-full items-center justify-center gap-2 rounded-lg bg-emerald-600 py-2.5 text-sm font-semibold text-white hover:bg-emerald-500 disabled:opacity-50"
                  >
                    Verify &amp; Continue
                    <ArrowRight className="h-4 w-4" />
                  </button>
                </form>
              )}

              <p className="pt-2 text-center text-xs text-slate-400">
                Already have a FinovaPOS workspace?{' '}
                <Link to="/billing" className="font-semibold text-emerald-400 hover:underline">
                  Sign in to Billing
                </Link>
              </p>
            </div>
          )}

          {step === 2 && (
            <form onSubmit={handleCreateWorkspace} className="space-y-4">
              <div className="grid gap-3 sm:grid-cols-2">
                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-300">Store / Business Name *</label>
                  <input
                    required
                    value={form.business_name}
                    onChange={(e) => setForm({ ...form, business_name: e.target.value })}
                    placeholder="e.g. BR Super Mart"
                    className={inputCls}
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-300">Store Type *</label>
                  <select
                    value={form.business_type}
                    onChange={(e) => setForm({ ...form, business_type: e.target.value })}
                    className={inputCls}
                  >
                    {BUSINESS_TYPES.map(([k, lbl]) => (
                      <option key={k} value={k}>{lbl}</option>
                    ))}
                  </select>
                </div>
              </div>

              <div className="grid gap-3 sm:grid-cols-2">
                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-300">Owner Full Name *</label>
                  <input
                    required
                    value={form.owner_name}
                    onChange={(e) => setForm({ ...form, owner_name: e.target.value })}
                    placeholder="Your full name"
                    className={inputCls}
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-300">10-Digit Mobile *</label>
                  <input
                    required
                    value={form.phone}
                    onChange={(e) => setForm({ ...form, phone: e.target.value })}
                    placeholder="9876543210"
                    className={inputCls}
                  />
                </div>
              </div>

              <div className="grid gap-3 sm:grid-cols-3">
                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-300">City *</label>
                  <input
                    required
                    value={form.city}
                    onChange={(e) => setForm({ ...form, city: e.target.value })}
                    placeholder="City"
                    className={inputCls}
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-300">State *</label>
                  <input
                    required
                    value={form.state}
                    onChange={(e) => setForm({ ...form, state: e.target.value })}
                    placeholder="State"
                    className={inputCls}
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-300">GSTIN (Optional)</label>
                  <input
                    value={form.gstin}
                    onChange={(e) => setForm({ ...form, gstin: e.target.value.toUpperCase() })}
                    placeholder="22AAAAA0000A1Z5"
                    className={inputCls}
                  />
                </div>
              </div>

              <div className="grid gap-3 sm:grid-cols-3">
                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-300">Password *</label>
                  <input
                    type="password"
                    required
                    minLength={6}
                    value={form.password}
                    onChange={(e) => setForm({ ...form, password: e.target.value })}
                    placeholder="Min 6 chars"
                    className={inputCls}
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-300">Billing Currency</label>
                  <select
                    value={form.currency}
                    onChange={(e) => setForm({ ...form, currency: e.target.value })}
                    className={inputCls}
                  >
                    <option value="INR">India (₹ INR)</option>
                    <option value="USD">International ($ USD)</option>
                  </select>
                </div>
                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-300">Renewal Cycle</label>
                  <select
                    value={form.billing_cycle}
                    onChange={(e) => setForm({ ...form, billing_cycle: e.target.value })}
                    className={inputCls}
                  >
                    <option value="MONTHLY">Monthly</option>
                    <option value="YEARLY">Yearly</option>
                  </select>
                </div>
              </div>

              <label className="flex items-center gap-2 text-xs text-slate-300">
                <input
                  type="checkbox"
                  checked={form.terms_accepted}
                  onChange={(e) => setForm({ ...form, terms_accepted: e.target.checked })}
                  className="h-4 w-4 rounded border-slate-600 accent-emerald-600"
                />
                I agree to the FinovaPOS Terms of Service (30-day free trial, zero auto-charge).
              </label>

              <button
                type="submit"
                disabled={loading}
                className="flex w-full items-center justify-center gap-2 rounded-lg bg-emerald-600 py-3 text-sm font-semibold text-white hover:bg-emerald-500 disabled:opacity-60"
              >
                {loading ? 'Provisioning Store…' : 'Create Single-Store Workspace'}
                <ArrowRight className="h-4 w-4" />
              </button>
            </form>
          )}

          {step === 3 && created && (
            <div className="space-y-5 text-center">
              <CheckCircle2 className="mx-auto h-12 w-12 text-emerald-400" />
              <div>
                <h1 className="text-2xl font-bold text-white">Your Store is Ready!</h1>
                <p className="mt-1.5 text-sm text-slate-400">
                  <strong className="text-white">{created.tenant?.name}</strong> is live with a{' '}
                  {created.subscription?.trial_days || 30}-day free trial and up to{' '}
                  {created.subscription?.max_counters || 5} billing counters.
                </p>
              </div>

              <div className="rounded-xl border border-slate-800 bg-[#0B1120] p-4 text-left text-xs">
                <div className="flex justify-between py-1">
                  <span className="text-slate-400">Store Code:</span>
                  <span className="font-mono font-semibold text-white">{created.store?.short_code}</span>
                </div>
                <div className="flex justify-between py-1">
                  <span className="text-slate-400">Owner Login Email:</span>
                  <span className="font-semibold text-white">{email}</span>
                </div>
                <div className="flex justify-between py-1">
                  <span className="text-slate-400">Counter 1 Ready:</span>
                  <span className="font-semibold text-emerald-400">POS-001 Auto-Provisioned</span>
                </div>
              </div>

              <div className="flex flex-col gap-2.5 sm:flex-row">
                <Link
                  to="/#download"
                  className="inline-flex flex-1 items-center justify-center gap-2 rounded-lg bg-emerald-600 px-4 py-2.5 text-xs font-semibold text-white hover:bg-emerald-500"
                >
                  <Download className="h-3.5 w-3.5" />
                  Download Desktop POS
                </Link>
                <Link
                  to="/billing"
                  className="inline-flex flex-1 items-center justify-center rounded-lg border border-slate-700 px-4 py-2.5 text-xs font-semibold text-slate-200 hover:border-slate-500"
                >
                  Open Billing Portal
                </Link>
              </div>
            </div>
          )}
        </div>
      </main>
    </div>
  );
}

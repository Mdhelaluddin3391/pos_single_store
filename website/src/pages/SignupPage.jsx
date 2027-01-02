import React, { useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { ArrowRight, CheckCircle2, Download, Mail } from 'lucide-react';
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
  const [step, setStep] = useState(1);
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
      if (res.access) localStorage.setItem(BILLING_TOKEN_KEY, res.access);
      setCreated(res);
      setStep(3);
    } catch (ex) {
      setErr(ex.message);
    } finally {
      setLoading(false);
    }
  }

  const inputCls =
    'h-10 w-full rounded-lg border border-[#1F1B16]/16 bg-[#FDFBF7] px-3 text-[14px] text-[#1F1B16] placeholder-[#7B7266] transition-colors focus:border-[#15803D] focus:outline-none';

  return (
    <div className="min-h-screen bg-[#F7F4EE] text-[#1F1B16]">
      <Navbar />
      <main className="mx-auto max-w-[560px] px-6 py-14">
        <div className="enter-rise rounded-2xl border border-[#1F1B16]/12 bg-[#FDFBF7] p-8 shadow-[0_8px_24px_rgba(31,27,22,0.05)]">
          {step < 3 && (
            <div className="mb-6 border-b border-[#1F1B16]/[0.08] pb-5">
              <div className="text-[12.5px] font-medium text-[#15803D]">
                Step {step} of 2 · 30-day free trial
              </div>
              <h1 className="font-display mt-1.5 text-[30px] font-normal leading-tight text-[#1F1B16]">
                {step === 1 ? 'Verify your owner email' : 'Configure your single store'}
              </h1>
              <p className="mt-1.5 text-[13.5px] text-[#5E554A]">
                No credit card required. Includes 1 store workspace and up to 5 billing counters.
              </p>
            </div>
          )}

          {err && (
            <div className="mb-4 rounded-lg border border-[#DC2626]/25 bg-[#FEF2F2] px-3.5 py-2.5 text-[13px] text-[#B91C1C]">
              {err}
            </div>
          )}

          {step === 1 && (
            <div className="space-y-4">
              <form onSubmit={handleSendOtp} className="space-y-2.5">
                <label className="block text-[13px] font-medium text-[#1F1B16]">Store owner email</label>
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
                    className="btn-tactile inline-flex h-10 shrink-0 items-center gap-1.5 rounded-lg bg-[#1F1B16] px-4 text-[13px] font-medium text-[#FDFBF7] hover:bg-[#332D25] disabled:opacity-50"
                  >
                    <Mail className="h-4 w-4" strokeWidth={1.5} />
                    {otpSent ? 'Resend' : 'Send code'}
                  </button>
                </div>
              </form>

              {otpSent && (
                <form onSubmit={handleVerifyOtp} className="space-y-3 border-t border-[#1F1B16]/[0.08] pt-4">
                  {debugOtp && (
                    <div className="rounded-lg border border-[#1F1B16]/12 bg-[#EFE9DF] px-3 py-2 text-[12.5px] text-[#1F1B16]">
                      Local verification code: <span className="font-mono-num font-semibold">{debugOtp}</span>
                    </div>
                  )}
                  <label className="block text-[13px] font-medium text-[#1F1B16]">6-digit verification code</label>
                  <input
                    type="text"
                    required
                    maxLength={6}
                    value={otp}
                    onChange={(e) => setOtp(e.target.value.replace(/\D/g, ''))}
                    placeholder="000000"
                    className={`${inputCls} font-mono-num tracking-[0.2em]`}
                  />
                  <button
                    type="submit"
                    disabled={loading || otp.length !== 6}
                    className="btn-tactile flex h-11 w-full items-center justify-center gap-2 rounded-lg bg-[#15803D] text-[14px] font-medium text-[#FDFBF7] hover:bg-[#166534] disabled:opacity-50"
                  >
                    Verify and continue
                    <ArrowRight className="h-4 w-4" strokeWidth={1.5} />
                  </button>
                </form>
              )}

              <p className="pt-2 text-center text-[13px] text-[#5E554A]">
                Already have a workspace?{' '}
                <Link to="/billing" className="font-medium text-[#15803D] hover:underline">
                  Sign in to billing
                </Link>
              </p>
            </div>
          )}

          {step === 2 && (
            <form onSubmit={handleCreateWorkspace} className="space-y-4">
              <div className="grid gap-3 sm:grid-cols-2">
                <div>
                  <label className="mb-1 block text-[12.5px] font-medium text-[#5E554A]">Store name</label>
                  <input
                    required
                    value={form.business_name}
                    onChange={(e) => setForm({ ...form, business_name: e.target.value })}
                    placeholder="Sharma Super Mart"
                    className={inputCls}
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[12.5px] font-medium text-[#5E554A]">Store category</label>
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
                  <label className="mb-1 block text-[12.5px] font-medium text-[#5E554A]">Owner full name</label>
                  <input
                    required
                    value={form.owner_name}
                    onChange={(e) => setForm({ ...form, owner_name: e.target.value })}
                    placeholder="Full name"
                    className={inputCls}
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[12.5px] font-medium text-[#5E554A]">10-digit mobile</label>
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
                  <label className="mb-1 block text-[12.5px] font-medium text-[#5E554A]">City</label>
                  <input required value={form.city} onChange={(e) => setForm({ ...form, city: e.target.value })} className={inputCls} />
                </div>
                <div>
                  <label className="mb-1 block text-[12.5px] font-medium text-[#5E554A]">State</label>
                  <input required value={form.state} onChange={(e) => setForm({ ...form, state: e.target.value })} className={inputCls} />
                </div>
                <div>
                  <label className="mb-1 block text-[12.5px] font-medium text-[#5E554A]">GSTIN (optional)</label>
                  <input value={form.gstin} onChange={(e) => setForm({ ...form, gstin: e.target.value.toUpperCase() })} className={inputCls} />
                </div>
              </div>

              <div className="grid gap-3 sm:grid-cols-3">
                <div>
                  <label className="mb-1 block text-[12.5px] font-medium text-[#5E554A]">Password</label>
                  <input
                    type="password"
                    required
                    minLength={6}
                    value={form.password}
                    onChange={(e) => setForm({ ...form, password: e.target.value })}
                    placeholder="6+ characters"
                    className={inputCls}
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[12.5px] font-medium text-[#5E554A]">Currency</label>
                  <select value={form.currency} onChange={(e) => setForm({ ...form, currency: e.target.value })} className={inputCls}>
                    <option value="INR">India (₹ INR)</option>
                    <option value="USD">Global ($ USD)</option>
                  </select>
                </div>
                <div>
                  <label className="mb-1 block text-[12.5px] font-medium text-[#5E554A]">Cycle</label>
                  <select value={form.billing_cycle} onChange={(e) => setForm({ ...form, billing_cycle: e.target.value })} className={inputCls}>
                    <option value="MONTHLY">Monthly</option>
                    <option value="YEARLY">Yearly</option>
                  </select>
                </div>
              </div>

              <label className="flex items-center gap-2.5 text-[13px] text-[#5E554A]">
                <input
                  type="checkbox"
                  checked={form.terms_accepted}
                  onChange={(e) => setForm({ ...form, terms_accepted: e.target.checked })}
                  className="h-4 w-4 rounded accent-[#15803D]"
                />
                I accept the FinovaPOS terms (30-day free trial, zero automatic charge)
              </label>

              <button
                type="submit"
                disabled={loading}
                className="btn-tactile flex h-11 w-full items-center justify-center gap-2 rounded-lg bg-[#1F1B16] text-[14px] font-medium text-[#FDFBF7] hover:bg-[#332D25] disabled:opacity-50"
              >
                {loading ? 'Creating store workspace…' : 'Create single-store workspace'}
                <ArrowRight className="h-4 w-4" strokeWidth={1.5} />
              </button>
            </form>
          )}

          {step === 3 && created && (
            <div className="space-y-5">
              <CheckCircle2 className="h-10 w-10 text-[#15803D]" strokeWidth={1.5} />
              <div>
                <h1 className="font-display text-[30px] font-normal text-[#1F1B16]">
                  Workspace provisioned
                </h1>
                <p className="mt-1.5 text-[14px] text-[#5E554A]">
                  <strong className="font-medium text-[#1F1B16]">{created.tenant?.name}</strong> is ready with a{' '}
                  {created.subscription?.trial_days || 30}-day free trial and Counter 1 pre-configured.
                </p>
              </div>

              <div className="divide-y divide-[#1F1B16]/[0.08] rounded-xl border border-[#1F1B16]/10 bg-[#F7F4EE] px-4 text-[13px]">
                <div className="flex justify-between py-2.5">
                  <span className="text-[#5E554A]">Store code</span>
                  <span className="font-mono-num font-medium text-[#1F1B16]">{created.store?.short_code}</span>
                </div>
                <div className="flex justify-between py-2.5">
                  <span className="text-[#5E554A]">Owner email</span>
                  <span className="font-medium text-[#1F1B16]">{email}</span>
                </div>
                <div className="flex justify-between py-2.5">
                  <span className="text-[#5E554A]">Default terminal</span>
                  <span className="font-mono-num text-[#15803D]">POS-001 active</span>
                </div>
              </div>

              <div className="flex flex-col gap-2.5 sm:flex-row">
                <Link
                  to="/#download"
                  className="btn-tactile inline-flex h-11 flex-1 items-center justify-center gap-2 rounded-lg bg-[#1F1B16] px-4 text-[13.5px] font-medium text-[#FDFBF7]"
                >
                  <Download className="h-4 w-4" strokeWidth={1.5} />
                  Download desktop app
                </Link>
                <Link
                  to="/billing"
                  className="btn-tactile inline-flex h-11 flex-1 items-center justify-center rounded-lg border border-[#1F1B16]/14 bg-[#FDFBF7] px-4 text-[13.5px] font-medium text-[#1F1B16]"
                >
                  Open billing portal
                </Link>
              </div>
            </div>
          )}
        </div>
      </main>
    </div>
  );
}

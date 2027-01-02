import React, { useEffect, useState } from 'react';
import { useParams, Link } from 'react-router-dom';
import {
  Bell,
  Building2,
  Check,
  CreditCard,
  FileText,
  Globe,
  LayoutDashboard,
  LogOut,
  MessageSquare,
  Plus,
  RefreshCw,
  Sliders,
  X,
} from 'lucide-react';
import { apiRequest, fmtMoney, openReceiptHtml, PLATFORM_TOKEN_KEY } from '../lib/api';

export default function PlatformConsolePage() {
  const { secretSlug } = useParams();
  const [slugValid, setSlugValid] = useState(null);
  const [token, setToken] = useState(() => localStorage.getItem(PLATFORM_TOKEN_KEY) || '');

  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [authErr, setAuthErr] = useState('');

  const [tab, setTab] = useState('overview');
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState('');

  const [overview, setOverview] = useState(null);
  const [tenants, setTenants] = useState([]);
  const [tenantQ, setTenantQ] = useState('');
  const [invoices, setInvoices] = useState([]);
  const [invFilter, setInvFilter] = useState('ALL');
  const [plans, setPlans] = useState([]);
  const [notifs, setNotifs] = useState([]);
  const [siteCfg, setSiteCfg] = useState(null);
  const [gateways, setGateways] = useState(null);
  const [tickets, setTickets] = useState([]);

  const [showNewTenant, setShowNewTenant] = useState(false);
  const [nt, setNt] = useState({
    name: '',
    owner_name: '',
    owner_phone: '',
    owner_email: '',
    owner_password: '',
    plan_code: 'OFFLINE_POS',
    status: 'TRIAL',
    billing_cycle: 'MONTHLY',
  });

  useEffect(() => {
    setSlugValid(null);
    apiRequest('/saas/platform/verify-path/', { method: 'POST', body: { slug: secretSlug || '' } })
      .then(() => setSlugValid(true))
      .catch(() => setSlugValid(false));
  }, [secretSlug]);

  function flash(msg) {
    setToast(msg);
    setTimeout(() => setToast(''), 4000);
  }

  async function loadAll(tok = token) {
    if (!tok) return;
    setBusy(true);
    try {
      const [ov, ts, invs, pls, nfs, wc, tks] = await Promise.all([
        apiRequest('/saas/platform/overview/', { token: tok }),
        apiRequest('/saas/platform/tenants/', { token: tok }),
        apiRequest('/saas/platform/invoices/', { token: tok }),
        apiRequest('/saas/platform/plans/', { token: tok }),
        apiRequest('/saas/platform/notifications/', { token: tok }),
        apiRequest('/saas/platform/website-config/', { token: tok }),
        apiRequest('/saas/platform/support/tickets/', { token: tok }),
      ]);
      setOverview(ov);
      setTenants(Array.isArray(ts) ? ts : []);
      setInvoices(Array.isArray(invs) ? invs : []);
      setPlans(Array.isArray(pls) ? pls : []);
      setNotifs(nfs?.notifications || []);
      setSiteCfg(wc?.config || null);
      setGateways(wc?.gateways || null);
      setTickets(Array.isArray(tks) ? tks : tks?.results || tks?.tickets || []);
    } catch (ex) {
      if (ex.status === 401 || ex.status === 403) {
        localStorage.removeItem(PLATFORM_TOKEN_KEY);
        setToken('');
        setAuthErr('Standalone Platform SuperAdmin account required (is_superuser=True, tenant=None).');
      } else {
        flash(ex.message);
      }
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    if (slugValid && token) loadAll(token);
  }, [slugValid, token]);

  async function handleLogin(e) {
    e.preventDefault();
    setAuthErr('');
    setBusy(true);
    try {
      const res = await apiRequest('/auth/admin-login/', {
        method: 'POST',
        body: { email: email.trim(), password },
      });
      const tok = res.access || res.token;
      await apiRequest('/saas/platform/overview/', { token: tok });
      localStorage.setItem(PLATFORM_TOKEN_KEY, tok);
      setToken(tok);
    } catch (ex) {
      setAuthErr(ex.message || 'SuperAdmin login failed.');
    } finally {
      setBusy(false);
    }
  }

  async function updateTenant(id, patch, msg) {
    try {
      await apiRequest(`/saas/platform/tenants/${id}/`, { method: 'PATCH', token, body: patch });
      flash(msg || 'Store updated');
      loadAll(token);
    } catch (ex) {
      flash(ex.message);
    }
  }

  async function handleCreateTenant(e) {
    e.preventDefault();
    try {
      await apiRequest('/saas/platform/tenants/', { method: 'POST', token, body: nt });
      setShowNewTenant(false);
      setNt({ name: '', owner_name: '', owner_phone: '', owner_email: '', owner_password: '', plan_code: 'OFFLINE_POS', status: 'TRIAL', billing_cycle: 'MONTHLY' });
      flash('Single-store customer created');
      loadAll(token);
    } catch (ex) {
      flash(ex.message);
    }
  }

  async function approveInvoice(id) {
    try {
      await apiRequest(`/saas/platform/invoices/${id}/approve/`, { method: 'POST', token, body: {} });
      flash('Payment approved and workspace unlocked');
      loadAll(token);
    } catch (ex) {
      flash(ex.message);
    }
  }

  async function rejectInvoice(id) {
    const reason = window.prompt('Rejection reason:', 'Payment reference could not be verified.');
    if (!reason) return;
    try {
      await apiRequest(`/saas/platform/invoices/${id}/reject/`, { method: 'POST', token, body: { reason } });
      flash('Invoice rejected');
      loadAll(token);
    } catch (ex) {
      flash(ex.message);
    }
  }

  async function savePlan(plan) {
    try {
      await apiRequest('/saas/platform/plans/', { method: 'PATCH', token, body: plan });
      flash(`Saved ${plan.name}`);
      loadAll(token);
    } catch (ex) {
      flash(ex.message);
    }
  }

  async function markNotif(id, status) {
    try {
      await apiRequest(`/saas/platform/notifications/${id}/`, { method: 'PATCH', token, body: { status } });
      loadAll(token);
    } catch (ex) {
      flash(ex.message);
    }
  }

  async function saveWebsiteConfig(e) {
    e.preventDefault();
    try {
      await apiRequest('/saas/platform/website-config/', { method: 'PATCH', token, body: siteCfg });
      flash('Website and payment settings saved');
      loadAll(token);
    } catch (ex) {
      flash(ex.message);
    }
  }

  async function replyTicket(id) {
    const body = window.prompt('Reply to store owner:');
    if (!body || !body.trim()) return;
    try {
      await apiRequest(`/saas/platform/support/tickets/${id}/reply/`, {
        method: 'POST',
        token,
        body: { body: body.trim(), status: 'WAITING_CUSTOMER' },
      });
      flash('Reply sent');
      loadAll(token);
    } catch (ex) {
      flash(ex.message);
    }
  }

  if (slugValid === null) {
    return <div className="flex min-h-screen items-center justify-center bg-[#F7F4EE] text-[13px] text-[#7B7266]">Loading…</div>;
  }

  if (slugValid === false) {
    return (
      <div className="flex min-h-screen flex-col items-center justify-center bg-[#F7F4EE] px-6 text-center text-[#1F1B16]">
        <h1 className="font-display text-[48px] font-normal">404</h1>
        <p className="mt-2 text-[14px] text-[#5E554A]">Page not found.</p>
        <Link to="/" className="btn-tactile mt-6 inline-flex h-10 items-center rounded-lg bg-[#1F1B16] px-4 text-[13px] font-medium text-[#FDFBF7]">
          Return home
        </Link>
      </div>
    );
  }

  const inputCls =
    'h-9 w-full rounded-lg border border-[#1F1B16]/16 bg-[#FDFBF7] px-3 text-[13px] text-[#1F1B16] placeholder-[#7B7266] focus:border-[#15803D] focus:outline-none';

  if (!token) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-[#F7F4EE] px-6">
        <div className="enter-rise w-full max-w-[420px] rounded-2xl border border-[#1F1B16]/12 bg-[#FDFBF7] p-8 shadow-[0_8px_24px_rgba(31,27,22,0.05)]">
          <div className="flex items-center gap-2.5">
            <img src="/logo.png" alt="FinovaPOS" className="h-7 w-7 rounded-md" />
            <div>
              <h1 className="text-[16px] font-medium text-[#1F1B16]">FinovaPOS Platform Console</h1>
              <p className="text-[12px] text-[#7B7266]">Owner SuperAdmin sign in</p>
            </div>
          </div>
          {authErr && (
            <div className="mt-4 rounded-lg border border-[#DC2626]/25 bg-[#FEF2F2] px-3 py-2 text-[12.5px] text-[#B91C1C]">
              {authErr}
            </div>
          )}
          <form onSubmit={handleLogin} className="mt-5 space-y-3.5">
            <div>
              <label className="mb-1 block text-[12.5px] font-medium text-[#5E554A]">Platform owner email</label>
              <input required value={email} onChange={(e) => setEmail(e.target.value)} className={inputCls} />
            </div>
            <div>
              <label className="mb-1 block text-[12.5px] font-medium text-[#5E554A]">Password</label>
              <input type="password" required value={password} onChange={(e) => setPassword(e.target.value)} className={inputCls} />
            </div>
            <button type="submit" disabled={busy} className="btn-tactile h-10 w-full rounded-lg bg-[#1F1B16] text-[13.5px] font-medium text-[#FDFBF7]">
              {busy ? 'Signing in…' : 'Sign in'}
            </button>
          </form>
        </div>
      </div>
    );
  }

  const visTenants = tenants.filter(
    (t) =>
      !tenantQ ||
      String(t.name || '').toLowerCase().includes(tenantQ.toLowerCase()) ||
      String(t.owner?.email || '').toLowerCase().includes(tenantQ.toLowerCase()) ||
      String(t.owner?.phone || '').includes(tenantQ),
  );
  const visInvoices = invoices.filter((i) => invFilter === 'ALL' || i.status === invFilter);

  const navItems = [
    ['overview', 'Overview', LayoutDashboard, 0],
    ['tenants', 'Customer stores', Building2, tenants.length],
    ['invoices', 'Invoices & approvals', CreditCard, overview?.pending_approvals_count || 0],
    ['plans', 'Plans & pricing', Sliders, 0],
    ['alerts', 'Expiry alerts', Bell, overview?.unread_alerts_count || 0],
    ['website', 'Website & gateways', Globe, 0],
    ['tickets', 'Support tickets', MessageSquare, overview?.open_tickets_count || 0],
  ];

  return (
    <div className="flex min-h-screen bg-[#FAFAFA] text-[#171717]">
      {/* Neutral Graphite Light Sidebar (240px) */}
      <aside className="flex w-60 shrink-0 flex-col border-r border-[#171717]/[0.08] bg-[#FFFFFF]">
        <div className="flex h-14 items-center gap-2.5 border-b border-[#171717]/[0.08] px-5">
          <img src="/logo.png" alt="FinovaPOS" className="h-6 w-6 rounded-md" />
          <span className="text-[14px] font-medium text-[#171717]">FinovaPOS</span>
          <span className="font-mono-num text-[11px] text-[#737373]">Admin</span>
        </div>

        <nav className="flex-1 space-y-0.5 p-3">
          {navItems.map(([k, lbl, Icon, badge]) => (
            <button
              key={k}
              onClick={() => setTab(k)}
              className={`flex h-9 w-full items-center justify-between rounded-lg px-3 text-[13.5px] transition-colors duration-150 ${
                tab === k
                  ? 'bg-[#F4F4F5] font-medium text-[#171717]'
                  : 'text-[#525252] hover:bg-[#FAFAFA] hover:text-[#171717]'
              }`}
            >
              <span className="flex items-center gap-2.5">
                <Icon className="h-4 w-4 text-[#737373]" strokeWidth={1.5} />
                {lbl}
              </span>
              {badge > 0 && <span className="font-mono-num text-[11.5px] text-[#737373]">{badge}</span>}
            </button>
          ))}
        </nav>

        <div className="border-t border-[#171717]/[0.08] p-3">
          <button
            onClick={() => {
              localStorage.removeItem(PLATFORM_TOKEN_KEY);
              setToken('');
            }}
            className="flex h-9 w-full items-center justify-center gap-2 rounded-lg border border-[#171717]/12 text-[13px] font-medium text-[#525252] hover:text-[#DC2626]"
          >
            <LogOut className="h-3.5 w-3.5" strokeWidth={1.5} />
            Sign out
          </button>
        </div>
      </aside>

      <div className="flex-1 overflow-y-auto px-8 py-6">
        <div className="mx-auto max-w-[1280px]">
          <div className="flex flex-wrap items-center justify-between gap-4 border-b border-[#171717]/[0.08] pb-4">
            <h1 className="text-[22px] font-medium tracking-[-0.01em] text-[#171717]">
              {navItems.find((n) => n[0] === tab)?.[1]}
            </h1>
            <div className="flex items-center gap-2.5">
              {toast && (
                <span className="rounded-lg border border-[#15803D]/25 bg-[#ECFDF5] px-3 py-1.5 text-[12.5px] font-medium text-[#166534]">
                  {toast}
                </span>
              )}
              <button
                onClick={() => loadAll(token)}
                className="btn-tactile inline-flex h-9 items-center gap-1.5 rounded-lg border border-[#171717]/12 bg-[#FFFFFF] px-3 text-[13px] font-medium text-[#171717]"
              >
                <RefreshCw className={`h-3.5 w-3.5 text-[#737373] ${busy ? 'animate-spin' : ''}`} strokeWidth={1.5} />
                Refresh
              </button>
            </div>
          </div>

          {tab === 'overview' && overview && (
            <div className="mt-6 space-y-6">
              <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
                {[
                  ['Est. MRR', fmtMoney(overview.mrr_estimate, 'INR'), 'Recurring active plans'],
                  ['Paid revenue', fmtMoney(overview.total_revenue_paid, 'INR'), `USD ${fmtMoney(overview.total_revenue_paid_usd, 'USD')}`],
                  ['Customer stores', String(overview.total_tenants), `${overview.active_tenants} active · ${overview.trial_tenants} trial`],
                  ['Pending approvals', String(overview.pending_approvals_count), `${overview.expiring_soon_count} expiring · ${overview.open_tickets_count} tickets`],
                ].map(([k, v, sub]) => (
                  <div key={k} className="rounded-xl border border-[#171717]/[0.08] bg-[#FFFFFF] p-5">
                    <div className="text-[12.5px] text-[#737373]">{k}</div>
                    <div className="font-mono-num mt-2 text-[28px] font-medium leading-none text-[#171717]">{v}</div>
                    <div className="mt-2 text-[12px] text-[#525252]">{sub}</div>
                  </div>
                ))}
              </div>

              {gateways && (
                <div className="rounded-xl border border-[#171717]/[0.08] bg-[#FFFFFF] p-5">
                  <div className="text-[14px] font-medium text-[#171717]">Payment gateway status</div>
                  <div className="mt-4 grid gap-4 text-[13px] sm:grid-cols-3">
                    <div className="rounded-lg border border-[#171717]/[0.08] bg-[#FAFAFA] p-4">
                      <div className="font-medium text-[#171717]">Razorpay (India)</div>
                      <div className={`mt-1 text-[12.5px] ${gateways.razorpay?.enabled ? 'text-[#15803D]' : 'text-[#737373]'}`}>
                        {gateways.razorpay?.enabled ? `Enabled (${gateways.razorpay.mode})` : 'Add live keys to backend/.env'}
                      </div>
                    </div>
                    <div className="rounded-lg border border-[#171717]/[0.08] bg-[#FAFAFA] p-4">
                      <div className="font-medium text-[#171717]">Stripe (International)</div>
                      <div className={`mt-1 text-[12.5px] ${gateways.stripe?.enabled ? 'text-[#15803D]' : 'text-[#737373]'}`}>
                        {gateways.stripe?.enabled ? `Enabled (${gateways.stripe.mode})` : 'Add live keys to backend/.env'}
                      </div>
                    </div>
                    <div className="rounded-lg border border-[#171717]/[0.08] bg-[#FAFAFA] p-4">
                      <div className="font-medium text-[#171717]">Direct UPI / Bank</div>
                      <div className="mt-1 text-[12.5px] text-[#525252]">
                        {gateways.manual_transfer?.company_upi_id || 'Set in Website & gateways tab'}
                      </div>
                    </div>
                  </div>
                </div>
              )}
            </div>
          )}

          {tab === 'tenants' && (
            <div className="mt-6 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <input
                  value={tenantQ}
                  onChange={(e) => setTenantQ(e.target.value)}
                  placeholder="Search stores, owner email, or mobile"
                  className="h-9 w-80 rounded-lg border border-[#171717]/14 bg-[#FFFFFF] px-3 text-[13px]"
                />
                <button
                  onClick={() => setShowNewTenant(!showNewTenant)}
                  className="btn-tactile inline-flex h-9 items-center gap-1.5 rounded-lg bg-[#171717] px-3.5 text-[13px] font-medium text-[#FFFFFF]"
                >
                  <Plus className="h-3.5 w-3.5" strokeWidth={1.5} />
                  Add customer store
                </button>
              </div>

              {showNewTenant && (
                <form onSubmit={handleCreateTenant} className="grid gap-3 rounded-xl border border-[#171717]/[0.08] bg-[#FFFFFF] p-4 sm:grid-cols-3">
                  <input required placeholder="Store name" value={nt.name} onChange={(e) => setNt({ ...nt, name: e.target.value })} className={inputCls} />
                  <input required placeholder="Owner name" value={nt.owner_name} onChange={(e) => setNt({ ...nt, owner_name: e.target.value })} className={inputCls} />
                  <input required placeholder="Owner phone" value={nt.owner_phone} onChange={(e) => setNt({ ...nt, owner_phone: e.target.value })} className={inputCls} />
                  <input required type="email" placeholder="Owner email" value={nt.owner_email} onChange={(e) => setNt({ ...nt, owner_email: e.target.value })} className={inputCls} />
                  <input required type="password" placeholder="Owner password" value={nt.owner_password} onChange={(e) => setNt({ ...nt, owner_password: e.target.value })} className={inputCls} />
                  <div className="flex gap-2">
                    <select value={nt.status} onChange={(e) => setNt({ ...nt, status: e.target.value })} className={inputCls}>
                      <option value="TRIAL">30-day trial</option>
                      <option value="ACTIVE">Active paid</option>
                    </select>
                    <button type="submit" className="btn-tactile h-9 shrink-0 rounded-lg bg-[#15803D] px-4 text-[13px] font-medium text-[#FFFFFF]">
                      Create
                    </button>
                  </div>
                </form>
              )}

              <div className="overflow-x-auto rounded-xl border border-[#171717]/[0.08] bg-[#FFFFFF]">
                <table className="w-full text-left text-[13px]">
                  <thead className="border-b border-[#171717]/[0.08] bg-[#FAFAFA] text-[#525252]">
                    <tr>
                      <th className="px-4 py-3 font-medium">Store</th>
                      <th className="px-4 py-3 font-medium">Owner</th>
                      <th className="px-4 py-3 font-medium">Status</th>
                      <th className="px-4 py-3 text-right font-medium">Days left</th>
                      <th className="px-4 py-3 text-right font-medium">Counters</th>
                      <th className="px-4 py-3 text-right font-medium">Actions</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#171717]/[0.06]">
                    {visTenants.map((t) => (
                      <tr key={t.id} className="hover:bg-[#FAFAFA]">
                        <td className="px-4 py-3">
                          <div className="font-medium text-[#171717]">{t.name}</div>
                          <div className="font-mono-num text-[11px] text-[#737373]">{t.slug}</div>
                        </td>
                        <td className="px-4 py-3 text-[#525252]">
                          <div>{t.owner?.name || '—'}</div>
                          <div className="text-[12px] text-[#737373]">{t.owner?.email} {t.owner?.phone ? `· ${t.owner.phone}` : ''}</div>
                        </td>
                        <td className="px-4 py-3 font-mono-num text-[12px]">
                          <span className={t.subscription?.status === 'ACTIVE' ? 'text-[#15803D]' : 'text-[#525252]'}>
                            {t.subscription?.status}
                          </span>
                        </td>
                        <td className="font-mono-num px-4 py-3 text-right text-[#171717]">
                          {t.subscription?.days_left ?? '∞'}
                        </td>
                        <td className="font-mono-num px-4 py-3 text-right text-[#525252]">
                          {t.usage?.active_counters ?? 1}/{t.subscription?.max_counters || 5}
                        </td>
                        <td className="px-4 py-3 text-right">
                          <div className="inline-flex gap-1.5">
                            <button
                              onClick={() => updateTenant(t.id, { extend_days: 30, status: 'ACTIVE', is_active: true }, `Extended ${t.name} +30d`)}
                              className="rounded-md border border-[#15803D]/30 px-2.5 py-1 text-[12px] font-medium text-[#15803D] hover:bg-[#15803D] hover:text-white"
                            >
                              +30d active
                            </button>
                            {t.slug !== 'default' && (
                              <button
                                onClick={() =>
                                  updateTenant(
                                    t.id,
                                    { status: t.subscription?.status === 'SUSPENDED' ? 'ACTIVE' : 'SUSPENDED', is_active: t.subscription?.status === 'SUSPENDED' },
                                    `Updated ${t.name}`,
                                  )
                                }
                                className="rounded-md border border-[#171717]/14 px-2.5 py-1 text-[12px] text-[#525252] hover:text-[#DC2626]"
                              >
                                {t.subscription?.status === 'SUSPENDED' ? 'Restore' : 'Suspend'}
                              </button>
                            )}
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {tab === 'invoices' && (
            <div className="mt-6 space-y-4">
              <div className="flex gap-2 text-[12.5px] font-medium">
                {['ALL', 'AWAITING_APPROVAL', 'PAID', 'PENDING', 'VOID'].map((st) => (
                  <button
                    key={st}
                    onClick={() => setInvFilter(st)}
                    className={`rounded-lg px-3 py-1.5 ${invFilter === st ? 'bg-[#171717] text-white' : 'border border-[#171717]/12 bg-[#FFFFFF] text-[#525252]'}`}
                  >
                    {st.replace('_', ' ')}
                  </button>
                ))}
              </div>

              <div className="overflow-x-auto rounded-xl border border-[#171717]/[0.08] bg-[#FFFFFF]">
                <table className="w-full text-left text-[13px]">
                  <thead className="border-b border-[#171717]/[0.08] bg-[#FAFAFA] text-[#525252]">
                    <tr>
                      <th className="px-4 py-3 font-medium">Invoice</th>
                      <th className="px-4 py-3 font-medium">Store</th>
                      <th className="px-4 py-3 font-medium">Gateway / UTR</th>
                      <th className="px-4 py-3 text-right font-medium">Amount</th>
                      <th className="px-4 py-3 font-medium">Status</th>
                      <th className="px-4 py-3 text-right font-medium">Actions</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#171717]/[0.06]">
                    {visInvoices.length === 0 ? (
                      <tr><td colSpan={6} className="px-4 py-8 text-center text-[#737373]">No invoices found.</td></tr>
                    ) : (
                      visInvoices.map((inv) => (
                        <tr key={inv.id} className="hover:bg-[#FAFAFA]">
                          <td className="font-mono-num px-4 py-3 font-medium text-[#171717]">{inv.invoice_number}</td>
                          <td className="px-4 py-3 text-[#171717]">{inv.tenant_name}</td>
                          <td className="px-4 py-3 text-[#525252]">
                            <div>{inv.gateway_label || inv.gateway}</div>
                            {(inv.payment_proof_ref || inv.payment_ref) && (
                              <div className="font-mono-num text-[11.5px] text-[#15803D]">
                                Ref: {inv.payment_proof_ref || inv.payment_ref}
                              </div>
                            )}
                          </td>
                          <td className="font-mono-num px-4 py-3 text-right font-medium text-[#171717]">{fmtMoney(inv.amount, inv.currency)}</td>
                          <td className="font-mono-num px-4 py-3 text-[12px] text-[#525252]">{inv.status}</td>
                          <td className="px-4 py-3 text-right">
                            <div className="inline-flex gap-1.5">
                              {inv.status !== 'PAID' && inv.status !== 'VOID' && (
                                <>
                                  <button onClick={() => approveInvoice(inv.id)} className="inline-flex items-center gap-1 rounded-md bg-[#15803D] px-2.5 py-1 text-[12px] font-medium text-white">
                                    <Check className="h-3 w-3" /> Approve
                                  </button>
                                  <button onClick={() => rejectInvoice(inv.id)} className="inline-flex items-center gap-1 rounded-md border border-[#DC2626]/30 px-2 py-1 text-[12px] text-[#DC2626]">
                                    <X className="h-3 w-3" /> Reject
                                  </button>
                                </>
                              )}
                              <button onClick={() => openReceiptHtml(`/saas/platform/invoices/${inv.id}/receipt/`, token)} className="inline-flex items-center gap-1 rounded-md border border-[#171717]/14 px-2 py-1 text-[12px] text-[#525252]">
                                <FileText className="h-3 w-3" /> Receipt
                              </button>
                            </div>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {tab === 'plans' && (
            <div className="mt-6 space-y-4">
              {plans.map((p, idx) => (
                <div key={p.id} className="rounded-xl border border-[#171717]/[0.08] bg-[#FFFFFF] p-5">
                  <div className="flex items-center justify-between border-b border-[#171717]/[0.08] pb-3">
                    <div>
                      <span className="text-[15px] font-medium text-[#171717]">{p.name}</span>
                      <span className="font-mono-num ml-2 text-[12px] text-[#737373]">({p.code})</span>
                    </div>
                    <span className="text-[12.5px] text-[#737373]">{p.subscribers_count || 0} stores</span>
                  </div>
                  <div className="mt-4 grid gap-3 sm:grid-cols-6">
                    {[
                      ['INR / month', 'price_monthly'],
                      ['INR / year', 'price_yearly'],
                      ['USD / month', 'price_monthly_usd'],
                      ['USD / year', 'price_yearly_usd'],
                      ['Trial days', 'trial_days'],
                      ['Max counters', 'max_counters'],
                    ].map(([lbl, key]) => (
                      <div key={key}>
                        <label className="mb-1 block text-[12px] text-[#737373]">{lbl}</label>
                        <input
                          type="number"
                          step="any"
                          value={p[key] ?? 0}
                          onChange={(e) => {
                            const copy = [...plans];
                            copy[idx] = { ...p, [key]: e.target.value };
                            setPlans(copy);
                          }}
                          className={inputCls}
                        />
                      </div>
                    ))}
                  </div>
                  <div className="mt-4 flex items-center justify-between">
                    <div className="flex gap-4 text-[13px] text-[#525252]">
                      <label className="flex items-center gap-1.5">
                        <input type="checkbox" checked={Boolean(p.is_active)} onChange={(e) => { const c = [...plans]; c[idx] = { ...p, is_active: e.target.checked }; setPlans(c); }} />
                        Active
                      </label>
                      <label className="flex items-center gap-1.5">
                        <input type="checkbox" checked={Boolean(p.is_public)} onChange={(e) => { const c = [...plans]; c[idx] = { ...p, is_public: e.target.checked }; setPlans(c); }} />
                        Public on website
                      </label>
                    </div>
                    <button onClick={() => savePlan(p)} className="btn-tactile h-9 rounded-lg bg-[#171717] px-4 text-[13px] font-medium text-white">
                      Save plan
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}

          {tab === 'alerts' && (
            <div className="mt-6 space-y-3">
              <div className="flex justify-end">
                <button
                  onClick={() => apiRequest('/saas/platform/notifications/sync/', { method: 'POST', token }).then((r) => { flash(r.message); loadAll(token); }).catch((e) => flash(e.message))}
                  className="btn-tactile h-9 rounded-lg border border-[#171717]/14 bg-[#FFFFFF] px-3.5 text-[13px] font-medium"
                >
                  Scan expiring subscriptions
                </button>
              </div>
              {notifs.length === 0 ? (
                <div className="rounded-xl border border-[#171717]/[0.08] bg-[#FFFFFF] p-8 text-center text-[13px] text-[#737373]">No active alerts.</div>
              ) : (
                notifs.map((n) => (
                  <div key={n.id} className="flex flex-wrap items-start justify-between gap-4 rounded-xl border border-[#171717]/[0.08] bg-[#FFFFFF] p-4">
                    <div>
                      <div className="text-[14px] font-medium text-[#171717]">{n.title}</div>
                      <p className="mt-1 text-[13px] text-[#525252]">{n.message}</p>
                      {(n.contact_phone || n.contact_email) && (
                        <p className="font-mono-num mt-1 text-[12px] text-[#737373]">
                          {n.contact_name} · {n.contact_phone} · {n.contact_email}
                        </p>
                      )}
                    </div>
                    <div className="flex gap-2">
                      <button onClick={() => markNotif(n.id, 'CALLED')} className="rounded-md border border-[#171717]/14 px-3 py-1.5 text-[12px]">Mark called</button>
                      <button onClick={() => markNotif(n.id, 'RESOLVED')} className="rounded-md bg-[#15803D] px-3 py-1.5 text-[12px] font-medium text-white">Resolve</button>
                    </div>
                  </div>
                ))
              )}
            </div>
          )}

          {tab === 'website' && siteCfg && (
            <form onSubmit={saveWebsiteConfig} className="mt-6 space-y-5">
              <div className="rounded-xl border border-[#171717]/[0.08] bg-[#FFFFFF] p-5">
                <h2 className="text-[15px] font-medium text-[#171717]">Brand, downloads &amp; support contact</h2>
                <div className="mt-4 grid gap-3 sm:grid-cols-2">
                  {[
                    ['Brand name', 'brand_name'],
                    ['Desktop app version', 'desktop_app_version'],
                    ['Sales / support phone', 'sales_phone'],
                    ['Sales email', 'sales_email'],
                    ['Windows .exe URL', 'download_windows_url'],
                    ['Linux binary URL', 'download_linux_url'],
                    ['Android Store APK URL', 'download_android_store_url'],
                    ['Company GSTIN', 'company_gstin'],
                  ].map(([lbl, key]) => (
                    <div key={key}>
                      <label className="mb-1 block text-[12px] text-[#737373]">{lbl}</label>
                      <input value={siteCfg[key] || ''} onChange={(e) => setSiteCfg({ ...siteCfg, [key]: e.target.value })} className={inputCls} />
                    </div>
                  ))}
                </div>
              </div>

              <div className="rounded-xl border border-[#171717]/[0.08] bg-[#FFFFFF] p-5">
                <h2 className="text-[15px] font-medium text-[#171717]">Direct UPI &amp; bank transfer details</h2>
                <div className="mt-4 grid gap-3 sm:grid-cols-2">
                  {[
                    ['Company UPI ID', 'company_upi_id'],
                    ['Bank name', 'bank_name'],
                    ['Account holder name', 'bank_account_name'],
                    ['Account number', 'bank_account_number'],
                    ['IFSC / SWIFT code', 'bank_ifsc'],
                  ].map(([lbl, key]) => (
                    <div key={key}>
                      <label className="mb-1 block text-[12px] text-[#737373]">{lbl}</label>
                      <input value={siteCfg[key] || ''} onChange={(e) => setSiteCfg({ ...siteCfg, [key]: e.target.value })} className={inputCls} />
                    </div>
                  ))}
                </div>
                <div className="mt-4 flex justify-end">
                  <button type="submit" className="btn-tactile h-10 rounded-lg bg-[#171717] px-5 text-[13px] font-medium text-white">
                    Save changes live
                  </button>
                </div>
              </div>
            </form>
          )}

          {tab === 'tickets' && (
            <div className="mt-6 space-y-3">
              {tickets.length === 0 ? (
                <div className="rounded-xl border border-[#171717]/[0.08] bg-[#FFFFFF] p-8 text-center text-[13px] text-[#737373]">No support tickets yet.</div>
              ) : (
                tickets.map((t) => (
                  <div key={t.id} className="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-[#171717]/[0.08] bg-[#FFFFFF] p-4">
                    <div>
                      <div className="text-[14px] font-medium text-[#171717]">
                        <span className="font-mono-num mr-2 text-[#15803D]">{t.ticket_number}</span>
                        {t.subject}
                      </div>
                      <div className="mt-1 text-[12.5px] text-[#525252]">
                        {t.tenant_name || '—'} · {t.category} · {t.status}
                      </div>
                    </div>
                    <button onClick={() => replyTicket(t.id)} className="btn-tactile h-9 rounded-lg bg-[#171717] px-3.5 text-[13px] font-medium text-white">
                      Reply
                    </button>
                  </div>
                ))
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

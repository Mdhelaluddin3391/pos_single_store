import React, { useEffect, useState } from 'react';
import { useParams, Link } from 'react-router-dom';
import {
  AlertTriangle,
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
  Shield,
  Sliders,
  X,
} from 'lucide-react';
import { apiRequest, fmtMoney, openReceiptHtml, PLATFORM_TOKEN_KEY } from '../lib/api';

export default function PlatformConsolePage() {
  const { secretSlug } = useParams();
  const [slugValid, setSlugValid] = useState(null); // null=checking, true, false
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

  // Create Tenant modal state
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
    apiRequest('/saas/platform/verify-path/', {
      method: 'POST',
      body: { slug: secretSlug || '' },
    })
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
        setAuthErr('SuperAdmin access required (standalone is_superuser with tenant=None).');
      } else {
        flash(`Error: ${ex.message}`);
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
      // Verify immediately against platform overview
      await apiRequest('/saas/platform/overview/', { token: tok });
      localStorage.setItem(PLATFORM_TOKEN_KEY, tok);
      setToken(tok);
    } catch (ex) {
      setAuthErr(ex.message || 'Platform SuperAdmin login failed.');
    } finally {
      setBusy(false);
    }
  }

  async function updateTenant(id, patch, msg) {
    try {
      await apiRequest(`/saas/platform/tenants/${id}/`, { method: 'PATCH', token, body: patch });
      flash(msg || 'Tenant updated.');
      loadAll(token);
    } catch (ex) {
      flash(`Error: ${ex.message}`);
    }
  }

  async function handleCreateTenant(e) {
    e.preventDefault();
    try {
      await apiRequest('/saas/platform/tenants/', { method: 'POST', token, body: nt });
      setShowNewTenant(false);
      setNt({
        name: '',
        owner_name: '',
        owner_phone: '',
        owner_email: '',
        owner_password: '',
        plan_code: 'OFFLINE_POS',
        status: 'TRIAL',
        billing_cycle: 'MONTHLY',
      });
      flash('New Single-Store tenant created!');
      loadAll(token);
    } catch (ex) {
      flash(`Error: ${ex.message}`);
    }
  }

  async function approveInvoice(id) {
    try {
      await apiRequest(`/saas/platform/invoices/${id}/approve/`, { method: 'POST', token, body: {} });
      flash('Payment approved & workspace unlocked!');
      loadAll(token);
    } catch (ex) {
      flash(`Error: ${ex.message}`);
    }
  }

  async function rejectInvoice(id) {
    const reason = window.prompt('Rejection reason (shown to store owner):', 'Payment reference could not be verified.');
    if (!reason) return;
    try {
      await apiRequest(`/saas/platform/invoices/${id}/reject/`, { method: 'POST', token, body: { reason } });
      flash('Invoice rejected.');
      loadAll(token);
    } catch (ex) {
      flash(`Error: ${ex.message}`);
    }
  }

  async function savePlan(plan) {
    try {
      await apiRequest('/saas/platform/plans/', { method: 'PATCH', token, body: plan });
      flash(`Plan "${plan.name}" saved.`);
      loadAll(token);
    } catch (ex) {
      flash(`Error: ${ex.message}`);
    }
  }

  async function markNotif(id, status) {
    try {
      await apiRequest(`/saas/platform/notifications/${id}/`, { method: 'PATCH', token, body: { status } });
      loadAll(token);
    } catch (ex) {
      flash(`Error: ${ex.message}`);
    }
  }

  async function saveWebsiteConfig(e) {
    e.preventDefault();
    try {
      await apiRequest('/saas/platform/website-config/', { method: 'PATCH', token, body: siteCfg });
      flash('Website & Payment settings updated live!');
      loadAll(token);
    } catch (ex) {
      flash(`Error: ${ex.message}`);
    }
  }

  async function replyTicket(id) {
    const body = window.prompt('Reply message to store owner:');
    if (!body || !body.trim()) return;
    try {
      await apiRequest(`/saas/platform/support/tickets/${id}/reply/`, {
        method: 'POST',
        token,
        body: { body: body.trim(), status: 'WAITING_CUSTOMER' },
      });
      flash('Reply sent to store owner.');
      loadAll(token);
    } catch (ex) {
      flash(`Error: ${ex.message}`);
    }
  }

  if (slugValid === null) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-[#0B1120] text-xs text-slate-500">
        Loading…
      </div>
    );
  }

  if (slugValid === false) {
    return (
      <div className="flex min-h-screen flex-col items-center justify-center bg-[#0B1120] px-5 text-center text-slate-300">
        <h1 className="text-4xl font-bold text-white">404</h1>
        <p className="mt-2 text-sm text-slate-400">The page you are looking for does not exist.</p>
        <Link to="/" className="mt-5 rounded-lg bg-emerald-600 px-4 py-2 text-xs font-semibold text-white">
          Return Home
        </Link>
      </div>
    );
  }

  const inputCls =
    'w-full rounded-lg border border-slate-700 bg-[#0B1120] px-3 py-2 text-xs text-white placeholder-slate-500 focus:border-emerald-500 focus:outline-none';

  if (!token) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-[#0B1120] px-5">
        <div className="w-full max-w-md rounded-2xl border border-slate-800 bg-[#111827] p-7">
          <div className="flex items-center gap-2.5">
            <img src="/logo.png" alt="FinovaPOS" className="h-8 w-8 rounded-lg" />
            <div>
              <h1 className="text-base font-bold text-white">FinovaPOS Platform Console</h1>
              <p className="text-[11px] text-slate-400">SuperAdmin Owner Authentication</p>
            </div>
          </div>
          {authErr && (
            <div className="mt-4 rounded-lg border border-red-500/30 bg-red-950/50 px-3 py-2 text-xs text-red-300">
              {authErr}
            </div>
          )}
          <form onSubmit={handleLogin} className="mt-5 space-y-3.5">
            <div>
              <label className="mb-1 block text-xs text-slate-300">Platform Owner Email</label>
              <input required value={email} onChange={(e) => setEmail(e.target.value)} className={inputCls} />
            </div>
            <div>
              <label className="mb-1 block text-xs text-slate-300">Password</label>
              <input type="password" required value={password} onChange={(e) => setPassword(e.target.value)} className={inputCls} />
            </div>
            <button
              type="submit"
              disabled={busy}
              className="w-full rounded-lg bg-emerald-600 py-2.5 text-xs font-semibold text-white hover:bg-emerald-500"
            >
              {busy ? 'Authenticating…' : 'Sign In to Platform Console'}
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
    ['tenants', 'Customer Stores', Building2, tenants.length],
    ['invoices', 'Invoices & Approvals', CreditCard, overview?.pending_approvals_count || 0],
    ['plans', 'Plans & Pricing', Sliders, 0],
    ['alerts', 'Expiry Alerts', Bell, overview?.unread_alerts_count || 0],
    ['website', 'Website & Gateways', Globe, 0],
    ['tickets', 'Support Tickets', MessageSquare, overview?.open_tickets_count || 0],
  ];

  return (
    <div className="flex min-h-screen bg-[#0B1120] text-slate-100">
      {/* Sidebar */}
      <aside className="flex w-60 shrink-0 flex-col border-r border-slate-800 bg-[#0F172A]">
        <div className="flex items-center gap-2.5 border-b border-slate-800 px-5 py-4">
          <img src="/logo.png" alt="FinovaPOS" className="h-7 w-7 rounded-md" />
          <div>
            <div className="text-sm font-bold text-white">FinovaPOS</div>
            <div className="text-[10px] font-semibold uppercase tracking-wider text-emerald-400">
              Platform Owner
            </div>
          </div>
        </div>
        <nav className="flex-1 space-y-1 p-3 text-xs font-medium">
          {navItems.map(([k, lbl, Icon, badge]) => (
            <button
              key={k}
              onClick={() => setTab(k)}
              className={`flex w-full items-center justify-between rounded-lg px-3 py-2.5 text-left ${
                tab === k ? 'bg-emerald-600/15 text-emerald-400' : 'text-slate-300 hover:bg-slate-800/60 hover:text-white'
              }`}
            >
              <span className="flex items-center gap-2.5">
                <Icon className="h-4 w-4" />
                {lbl}
              </span>
              {badge > 0 && (
                <span className="rounded-full bg-slate-800 px-2 py-0.5 text-[10px] font-bold text-slate-200">
                  {badge}
                </span>
              )}
            </button>
          ))}
        </nav>
        <div className="border-t border-slate-800 p-3">
          <button
            onClick={() => {
              localStorage.removeItem(PLATFORM_TOKEN_KEY);
              setToken('');
            }}
            className="flex w-full items-center justify-center gap-2 rounded-lg border border-slate-700 py-2 text-xs font-semibold text-slate-300 hover:border-red-500/50 hover:text-red-300"
          >
            <LogOut className="h-3.5 w-3.5" />
            Sign Out
          </button>
        </div>
      </aside>

      {/* Main Content */}
      <div className="flex-1 overflow-y-auto p-6">
        <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-800 pb-4">
          <h1 className="text-xl font-bold text-white">
            {navItems.find((n) => n[0] === tab)?.[1] || 'Platform Console'}
          </h1>
          <div className="flex items-center gap-2">
            {toast && (
              <span className="rounded-lg border border-emerald-500/30 bg-emerald-950/50 px-3 py-1.5 text-xs font-medium text-emerald-300">
                {toast}
              </span>
            )}
            <button
              onClick={() => loadAll(token)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 px-3 py-1.5 text-xs font-semibold text-slate-200 hover:border-slate-500"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${busy ? 'animate-spin' : ''}`} />
              Refresh
            </button>
          </div>
        </div>

        {/* OVERVIEW */}
        {tab === 'overview' && overview && (
          <div className="mt-6 space-y-6">
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
              {[
                ['Est. MRR (INR)', fmtMoney(overview.mrr_estimate, 'INR'), 'Recurring active plans', 'text-emerald-400'],
                ['Total Collected', `${fmtMoney(overview.total_revenue_paid, 'INR')} · ${fmtMoney(overview.total_revenue_paid_usd, 'USD')}`, 'Paid SaaS invoices', 'text-white'],
                ['Customer Stores', `${overview.total_tenants} (${overview.active_tenants} active · ${overview.trial_tenants} trial)`, `${overview.suspended_tenants} suspended`, 'text-white'],
                ['Needs Attention', `${overview.pending_approvals_count} proofs · ${overview.expiring_soon_count} expiring`, `${overview.open_tickets_count} open tickets`, 'text-amber-400'],
              ].map(([k, v, sub, col]) => (
                <div key={k} className="rounded-xl border border-slate-800 bg-[#111827] p-4">
                  <div className="text-[11px] font-medium text-slate-400">{k}</div>
                  <div className={`mt-1.5 text-xl font-bold tabular-nums ${col}`}>{v}</div>
                  <div className="mt-1 text-[11px] text-slate-500">{sub}</div>
                </div>
              ))}
            </div>

            {gateways && (
              <div className="rounded-xl border border-slate-800 bg-[#111827] p-5">
                <div className="text-sm font-semibold text-white">Live Payment Gateway Readiness</div>
                <div className="mt-3 grid gap-3 text-xs sm:grid-cols-3">
                  <div className="rounded-lg border border-slate-800 bg-[#0B1120] p-3.5">
                    <div className="font-semibold text-white">Razorpay (India INR)</div>
                    <div className={`mt-1 font-semibold ${gateways.razorpay?.enabled ? 'text-emerald-400' : 'text-amber-400'}`}>
                      {gateways.razorpay?.enabled ? `Enabled (${gateways.razorpay.mode})` : 'Not Configured (.env keys needed)'}
                    </div>
                  </div>
                  <div className="rounded-lg border border-slate-800 bg-[#0B1120] p-3.5">
                    <div className="font-semibold text-white">Stripe (International USD/INR)</div>
                    <div className={`mt-1 font-semibold ${gateways.stripe?.enabled ? 'text-emerald-400' : 'text-amber-400'}`}>
                      {gateways.stripe?.enabled ? `Enabled (${gateways.stripe.mode})` : 'Not Configured (.env keys needed)'}
                    </div>
                  </div>
                  <div className="rounded-lg border border-slate-800 bg-[#0B1120] p-3.5">
                    <div className="font-semibold text-white">Direct Manual UPI / Bank</div>
                    <div className={`mt-1 font-semibold ${gateways.manual_transfer?.upi_configured || gateways.manual_transfer?.bank_configured ? 'text-emerald-400' : 'text-amber-400'}`}>
                      {gateways.manual_transfer?.upi_configured ? `UPI: ${gateways.manual_transfer.company_upi_id}` : 'Configure UPI/Bank in Website tab'}
                    </div>
                  </div>
                </div>
              </div>
            )}
          </div>
        )}

        {/* TENANTS */}
        {tab === 'tenants' && (
          <div className="mt-6 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <input
                value={tenantQ}
                onChange={(e) => setTenantQ(e.target.value)}
                placeholder="Search customer store, owner email, or phone..."
                className="max-w-sm rounded-lg border border-slate-700 bg-[#111827] px-3.5 py-2 text-xs text-white"
              />
              <button
                onClick={() => setShowNewTenant(!showNewTenant)}
                className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-emerald-500"
              >
                <Plus className="h-3.5 w-3.5" />
                Onboard Customer Store
              </button>
            </div>

            {showNewTenant && (
              <form onSubmit={handleCreateTenant} className="grid gap-3 rounded-xl border border-slate-800 bg-[#111827] p-4 sm:grid-cols-3">
                <input required placeholder="Store Name *" value={nt.name} onChange={(e) => setNt({ ...nt, name: e.target.value })} className={inputCls} />
                <input required placeholder="Owner Name *" value={nt.owner_name} onChange={(e) => setNt({ ...nt, owner_name: e.target.value })} className={inputCls} />
                <input required placeholder="Owner Phone *" value={nt.owner_phone} onChange={(e) => setNt({ ...nt, owner_phone: e.target.value })} className={inputCls} />
                <input required type="email" placeholder="Owner Email *" value={nt.owner_email} onChange={(e) => setNt({ ...nt, owner_email: e.target.value })} className={inputCls} />
                <input required type="password" placeholder="Owner Password *" value={nt.owner_password} onChange={(e) => setNt({ ...nt, owner_password: e.target.value })} className={inputCls} />
                <div className="flex gap-2">
                  <select value={nt.status} onChange={(e) => setNt({ ...nt, status: e.target.value })} className={inputCls}>
                    <option value="TRIAL">30-Day Trial</option>
                    <option value="ACTIVE">Active Paid</option>
                  </select>
                  <button type="submit" className="shrink-0 rounded-lg bg-emerald-600 px-4 text-xs font-semibold text-white">
                    Create
                  </button>
                </div>
              </form>
            )}

            <div className="overflow-x-auto rounded-xl border border-slate-800">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-slate-800 bg-[#111827] text-slate-400">
                  <tr>
                    <th className="px-4 py-3">Store / Tenant</th>
                    <th className="px-4 py-3">Owner Contact</th>
                    <th className="px-4 py-3">Plan &amp; Status</th>
                    <th className="px-4 py-3 text-right">Days Left</th>
                    <th className="px-4 py-3 text-right">Counters / Staff</th>
                    <th className="px-4 py-3 text-right">Quick Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800 bg-[#0F172A]">
                  {visTenants.map((t) => (
                    <tr key={t.id}>
                      <td className="px-4 py-3">
                        <div className="font-semibold text-white">{t.name}</div>
                        <div className="font-mono text-[10px] text-slate-500">{t.slug}</div>
                      </td>
                      <td className="px-4 py-3 text-slate-300">
                        <div>{t.owner?.name || '—'}</div>
                        <div className="text-[11px] text-slate-400">{t.owner?.email} {t.owner?.phone ? `· ${t.owner.phone}` : ''}</div>
                      </td>
                      <td className="px-4 py-3">
                        <span className="font-semibold text-white">{t.subscription?.plan_name}</span>
                        <span className={`ml-2 rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                          t.subscription?.status === 'ACTIVE' ? 'bg-emerald-500/15 text-emerald-400'
                            : t.subscription?.status === 'TRIAL' ? 'bg-amber-500/15 text-amber-300'
                              : 'bg-red-500/15 text-red-400'
                        }`}>
                          {t.subscription?.status}
                        </span>
                      </td>
                      <td className="px-4 py-3 text-right font-mono font-semibold text-white">
                        {t.subscription?.days_left ?? '∞'}
                      </td>
                      <td className="px-4 py-3 text-right tabular-nums text-slate-300">
                        {t.usage?.active_counters ?? 1}/{t.subscription?.max_counters || 5} PCs · {t.usage?.active_staff ?? 0} staff
                      </td>
                      <td className="px-4 py-3 text-right">
                        <div className="inline-flex gap-1.5">
                          <button
                            onClick={() => updateTenant(t.id, { extend_days: 30, status: 'ACTIVE', is_active: true }, `Extended ${t.name} by 30 days`)}
                            className="rounded border border-emerald-500/40 px-2 py-1 text-[11px] font-semibold text-emerald-400 hover:bg-emerald-600 hover:text-white"
                          >
                            +30d Active
                          </button>
                          {t.slug !== 'default' && (
                            <button
                              onClick={() =>
                                updateTenant(
                                  t.id,
                                  { status: t.subscription?.status === 'SUSPENDED' ? 'ACTIVE' : 'SUSPENDED', is_active: t.subscription?.status === 'SUSPENDED' },
                                  `Updated status for ${t.name}`,
                                )
                              }
                              className="rounded border border-slate-700 px-2 py-1 text-[11px] text-slate-300 hover:border-red-500/50 hover:text-red-300"
                            >
                              {t.subscription?.status === 'SUSPENDED' ? 'Unsuspend' : 'Suspend'}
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

        {/* INVOICES & APPROVALS */}
        {tab === 'invoices' && (
          <div className="mt-6 space-y-4">
            <div className="flex gap-2 text-xs font-semibold">
              {['ALL', 'AWAITING_APPROVAL', 'PAID', 'PENDING', 'VOID'].map((st) => (
                <button
                  key={st}
                  onClick={() => setInvFilter(st)}
                  className={`rounded-lg px-3 py-1.5 ${invFilter === st ? 'bg-emerald-600 text-white' : 'border border-slate-800 bg-[#111827] text-slate-300'}`}
                >
                  {st.replace('_', ' ')}
                </button>
              ))}
            </div>

            <div className="overflow-x-auto rounded-xl border border-slate-800">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-slate-800 bg-[#111827] text-slate-400">
                  <tr>
                    <th className="px-4 py-3">Invoice</th>
                    <th className="px-4 py-3">Store</th>
                    <th className="px-4 py-3">Gateway / UTR</th>
                    <th className="px-4 py-3 text-right">Amount</th>
                    <th className="px-4 py-3">Status</th>
                    <th className="px-4 py-3 text-right">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800 bg-[#0F172A]">
                  {visInvoices.length === 0 ? (
                    <tr>
                      <td colSpan={6} className="px-4 py-8 text-center text-slate-500">No invoices matching filter.</td>
                    </tr>
                  ) : (
                    visInvoices.map((inv) => (
                      <tr key={inv.id}>
                        <td className="px-4 py-3 font-mono font-semibold text-white">{inv.invoice_number}</td>
                        <td className="px-4 py-3 text-slate-200">{inv.tenant_name}</td>
                        <td className="px-4 py-3 text-slate-400">
                          <div>{inv.gateway_label || inv.gateway}</div>
                          {(inv.payment_proof_ref || inv.payment_ref) && (
                            <div className="font-mono text-[11px] text-emerald-400">
                              Ref: {inv.payment_proof_ref || inv.payment_ref}
                            </div>
                          )}
                        </td>
                        <td className="px-4 py-3 text-right font-semibold tabular-nums text-white">
                          {fmtMoney(inv.amount, inv.currency)}
                        </td>
                        <td className="px-4 py-3">{inv.status}</td>
                        <td className="px-4 py-3 text-right">
                          <div className="inline-flex gap-1.5">
                            {inv.status !== 'PAID' && inv.status !== 'VOID' && (
                              <>
                                <button onClick={() => approveInvoice(inv.id)} className="inline-flex items-center gap-1 rounded bg-emerald-600 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-emerald-500">
                                  <Check className="h-3 w-3" /> Approve
                                </button>
                                <button onClick={() => rejectInvoice(inv.id)} className="inline-flex items-center gap-1 rounded border border-red-500/40 px-2 py-1 text-[11px] text-red-300 hover:bg-red-600 hover:text-white">
                                  <X className="h-3 w-3" /> Reject
                                </button>
                              </>
                            )}
                            <button
                              onClick={() => openReceiptHtml(`/saas/platform/invoices/${inv.id}/receipt/`, token)}
                              className="inline-flex items-center gap-1 rounded border border-slate-700 px-2 py-1 text-[11px] text-slate-300"
                            >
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

        {/* PLANS */}
        {tab === 'plans' && (
          <div className="mt-6 space-y-4">
            {plans.map((p, idx) => (
              <div key={p.id} className="rounded-xl border border-slate-800 bg-[#111827] p-5">
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-3">
                  <div>
                    <span className="text-sm font-bold text-white">{p.name}</span>
                    <span className="ml-2 font-mono text-xs text-slate-400">({p.code})</span>
                  </div>
                  <span className="text-xs text-slate-400">{p.subscribers_count || 0} stores on this plan</span>
                </div>
                <div className="mt-4 grid gap-3 sm:grid-cols-6">
                  {[
                    ['INR / Mo', 'price_monthly'],
                    ['INR / Yr', 'price_yearly'],
                    ['USD / Mo', 'price_monthly_usd'],
                    ['USD / Yr', 'price_yearly_usd'],
                    ['Trial Days', 'trial_days'],
                    ['Max Counters', 'max_counters'],
                  ].map(([lbl, key]) => (
                    <div key={key}>
                      <label className="mb-1 block text-[11px] text-slate-400">{lbl}</label>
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
                  <div className="flex gap-4 text-xs text-slate-300">
                    <label className="flex items-center gap-1.5">
                      <input
                        type="checkbox"
                        checked={Boolean(p.is_active)}
                        onChange={(e) => {
                          const copy = [...plans];
                          copy[idx] = { ...p, is_active: e.target.checked };
                          setPlans(copy);
                        }}
                      />
                      Active
                    </label>
                    <label className="flex items-center gap-1.5">
                      <input
                        type="checkbox"
                        checked={Boolean(p.is_public)}
                        onChange={(e) => {
                          const copy = [...plans];
                          copy[idx] = { ...p, is_public: e.target.checked };
                          setPlans(copy);
                        }}
                      />
                      Show on Website
                    </label>
                  </div>
                  <button onClick={() => savePlan(p)} className="rounded-lg bg-emerald-600 px-4 py-2 text-xs font-semibold text-white hover:bg-emerald-500">
                    Save Plan
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}

        {/* ALERTS */}
        {tab === 'alerts' && (
          <div className="mt-6 space-y-3">
            <div className="flex justify-end">
              <button
                onClick={() =>
                  apiRequest('/saas/platform/notifications/sync/', { method: 'POST', token })
                    .then((r) => {
                      flash(r.message);
                      loadAll(token);
                    })
                    .catch((e) => flash(e.message))
                }
                className="rounded-lg border border-slate-700 px-3 py-1.5 text-xs font-semibold text-slate-200 hover:border-slate-500"
              >
                Scan Expiring Subscriptions Now
              </button>
            </div>
            {notifs.length === 0 ? (
              <div className="rounded-xl border border-slate-800 bg-[#111827] p-8 text-center text-xs text-slate-500">
                No renewal or payment alerts right now.
              </div>
            ) : (
              notifs.map((n) => (
                <div key={n.id} className="flex flex-wrap items-start justify-between gap-4 rounded-xl border border-slate-800 bg-[#111827] p-4">
                  <div>
                    <div className="flex items-center gap-2 text-xs">
                      <AlertTriangle className={`h-3.5 w-3.5 ${n.severity === 'URGENT' ? 'text-red-400' : 'text-amber-400'}`} />
                      <span className="font-semibold text-white">{n.title}</span>
                      <span className="rounded bg-slate-800 px-2 py-0.5 text-[10px] text-slate-300">{n.status}</span>
                    </div>
                    <p className="mt-1 text-xs text-slate-400">{n.message}</p>
                    {(n.contact_phone || n.contact_email) && (
                      <p className="mt-1 text-[11px] text-slate-300">
                        Contact: {n.contact_name} · {n.contact_phone} · {n.contact_email}
                      </p>
                    )}
                  </div>
                  <div className="flex gap-1.5">
                    <button onClick={() => markNotif(n.id, 'CALLED')} className="rounded border border-slate-700 px-2.5 py-1 text-[11px] text-slate-200">
                      Mark Called
                    </button>
                    <button onClick={() => markNotif(n.id, 'RESOLVED')} className="rounded bg-emerald-600/20 px-2.5 py-1 text-[11px] font-semibold text-emerald-300">
                      Resolve
                    </button>
                  </div>
                </div>
              ))
            )}
          </div>
        )}

        {/* WEBSITE & GATEWAYS CMS */}
        {tab === 'website' && siteCfg && (
          <form onSubmit={saveWebsiteConfig} className="mt-6 space-y-5">
            <div className="rounded-xl border border-slate-800 bg-[#111827] p-5">
              <h2 className="text-sm font-semibold text-white">Brand, Downloads &amp; Support Contact</h2>
              <div className="mt-4 grid gap-3 sm:grid-cols-2">
                {[
                  ['Brand Name', 'brand_name'],
                  ['Desktop App Version', 'desktop_app_version'],
                  ['Hero Title', 'hero_title'],
                  ['Sales / Support Phone', 'sales_phone'],
                  ['Sales WhatsApp', 'sales_whatsapp'],
                  ['Sales Email', 'sales_email'],
                  ['Windows .exe URL', 'download_windows_url'],
                  ['Linux Binary URL', 'download_linux_url'],
                  ['Android Store APK URL', 'download_android_store_url'],
                  ['Company Legal Name', 'company_legal_name'],
                  ['Company GSTIN', 'company_gstin'],
                ].map(([lbl, key]) => (
                  <div key={key}>
                    <label className="mb-1 block text-[11px] text-slate-400">{lbl}</label>
                    <input
                      value={siteCfg[key] || ''}
                      onChange={(e) => setSiteCfg({ ...siteCfg, [key]: e.target.value })}
                      className={inputCls}
                    />
                  </div>
                ))}
              </div>
            </div>

            <div className="rounded-xl border border-slate-800 bg-[#111827] p-5">
              <h2 className="text-sm font-semibold text-white">Direct Manual UPI &amp; Bank Account Details</h2>
              <p className="mt-1 text-xs text-slate-400">
                Shown to Indian &amp; international customers on /billing for zero-fee manual bank/UPI transfer.
              </p>
              <div className="mt-4 grid gap-3 sm:grid-cols-2">
                {[
                  ['Company UPI ID (e.g. finovapos@okaxis)', 'company_upi_id'],
                  ['Bank Name', 'bank_name'],
                  ['Account Holder Name', 'bank_account_name'],
                  ['Account Number', 'bank_account_number'],
                  ['IFSC / SWIFT Code', 'bank_ifsc'],
                ].map(([lbl, key]) => (
                  <div key={key}>
                    <label className="mb-1 block text-[11px] text-slate-400">{lbl}</label>
                    <input
                      value={siteCfg[key] || ''}
                      onChange={(e) => setSiteCfg({ ...siteCfg, [key]: e.target.value })}
                      className={inputCls}
                    />
                  </div>
                ))}
              </div>
              <div className="mt-4 flex justify-end">
                <button type="submit" className="rounded-lg bg-emerald-600 px-5 py-2.5 text-xs font-semibold text-white hover:bg-emerald-500">
                  Save Website &amp; Payment Config Live
                </button>
              </div>
            </div>
          </form>
        )}

        {/* SUPPORT TICKETS */}
        {tab === 'tickets' && (
          <div className="mt-6 space-y-3">
            {tickets.length === 0 ? (
              <div className="rounded-xl border border-slate-800 bg-[#111827] p-8 text-center text-xs text-slate-500">
                No customer support tickets yet.
              </div>
            ) : (
              tickets.map((t) => (
                <div key={t.id} className="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-slate-800 bg-[#111827] p-4">
                  <div>
                    <div className="flex items-center gap-2 text-xs">
                      <span className="font-mono text-emerald-400">{t.ticket_number}</span>
                      <span className="font-semibold text-white">{t.subject}</span>
                      <span className="rounded bg-slate-800 px-2 py-0.5 text-[10px]">{t.status}</span>
                    </div>
                    <div className="mt-1 text-xs text-slate-400">
                      Store: {t.tenant_name || '—'} · Category: {t.category} · Priority: {t.priority}
                    </div>
                  </div>
                  <button
                    onClick={() => replyTicket(t.id)}
                    className="rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-500"
                  >
                    Reply
                  </button>
                </div>
              ))
            )}
          </div>
        )}
      </div>
    </div>
  );
}

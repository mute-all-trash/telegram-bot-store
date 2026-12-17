import { useEffect, useState, type ReactNode } from "react";
import { NavLink, Navigate, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, ArrowUpRight, Boxes, ChevronDown, CircleAlert, ClipboardList, LayoutDashboard, LogOut, Menu, Package, Plus, Search, Settings2, ShieldCheck, ShoppingBag, Users, X } from "lucide-react";
import { api, dateTime, money } from "./api";
import type { Admin, AdminUser, AuditLog, Category, Order, PaymentReview, PaymentReviewResult, Product, ProductPage } from "./api";

type Session = { admin: Admin; token: string };

function clearStoredSession() {
  try {
    sessionStorage.removeItem("admin_session");
    sessionStorage.removeItem("admin_access_token");
  } catch {
    // Storage can be unavailable in restricted browser contexts.
  }
}

function readStoredSession(): Session | null {
  try {
    const raw = sessionStorage.getItem("admin_session");
    if (!raw) return null;
    const value: unknown = JSON.parse(raw);
    if (!value || typeof value !== "object") {
      clearStoredSession();
      return null;
    }
    const candidate = value as Partial<Session>;
    const admin = candidate.admin;
    const accessToken = sessionStorage.getItem("admin_access_token");
    if (
      typeof candidate.token !== "string" ||
      !candidate.token ||
      candidate.token !== accessToken ||
      !admin ||
      typeof admin.id !== "string" ||
      typeof admin.email !== "string" ||
      typeof admin.full_name !== "string" ||
      !["owner", "admin", "manager"].includes(admin.role)
    ) {
      clearStoredSession();
      return null;
    }
    return candidate as Session;
  } catch {
    clearStoredSession();
    return null;
  }
}
const titleMap: Record<string, string> = { "/": "Overview", "/products": "Products", "/categories": "Categories", "/orders": "Orders", "/team": "Team access", "/activity": "Audit log" };

function useSession() {
  const [session, setSession] = useState<Session | null>(readStoredSession);
  const navigate = useNavigate();
  useEffect(() => {
    const onUnauthorized = () => {
      clearStoredSession();
      setSession(null);
      navigate("/login");
    };
    window.addEventListener("admin:unauthorized", onUnauthorized);
    return () => window.removeEventListener("admin:unauthorized", onUnauthorized);
  }, [navigate]);
  const login = (value: Session): boolean => {
    try {
      sessionStorage.setItem("admin_session", JSON.stringify(value));
      sessionStorage.setItem("admin_access_token", value.token);
    } catch {
      clearStoredSession();
      return false;
    }
    setSession(value);
    return true;
  };
  const logout = () => {
    clearStoredSession();
    setSession(null);
    navigate("/login");
  };
  return { session, login, logout };
}

function Login({ onLogin, onDemo }: { onLogin: (s: Session) => boolean; onDemo: () => void }) {
  const [email, setEmail] = useState(""); const [password, setPassword] = useState(""); const [error, setError] = useState("");
  const mutation = useMutation({ mutationFn: () => api<{ access_token: string; admin: Admin }>("/admin/auth/login", { method: "POST", body: JSON.stringify({ email, password }) }), onSuccess: data => { if (!onLogin({ admin: data.admin, token: data.access_token })) setError("Browser storage is unavailable. Enable site storage and try again."); }, onError: e => setError((e as Error).message) });
  return <main className="login-shell"><section className="login-card"><div className="brand-mark"><ShoppingBag size={21}/></div><p className="eyebrow">TELEGRAM STORE</p><h1>Welcome back</h1><p className="muted">Sign in to manage your store.</p><form onSubmit={e => { e.preventDefault(); setError(""); mutation.mutate(); }} className="form-stack"><label>Email address<input type="email" autoComplete="username" required value={email} onChange={e => setEmail(e.target.value)} placeholder="you@company.com"/></label><label>Password<input type="password" autoComplete="current-password" required value={password} onChange={e => setPassword(e.target.value)} placeholder="Your password"/></label>{error && <div className="alert"><CircleAlert size={16}/>{error}</div>}<button className="btn btn-primary btn-full" disabled={mutation.isPending}>{mutation.isPending ? "Signing in…" : "Sign in"}</button></form><button type="button" className="btn btn-outline btn-full demo-entry" onClick={onDemo}>Посмотреть демо-админку</button><p className="login-foot">Демо работает на вымышленных данных и доступно только для просмотра.</p></section></main>;
}

function Shell({ admin, logout, demo = false }: { admin: Admin; logout: () => void; demo?: boolean }) {
  const [mobileOpen, setMobileOpen] = useState(false); const location = useLocation();
  const links = [{ to: "/", label: "Overview", icon: LayoutDashboard }, { to: "/products", label: "Products", icon: Package }, { to: "/categories", label: "Categories", icon: Boxes }, { to: "/orders", label: "Orders", icon: ShoppingBag }, ...(admin.role === "owner" ? [{ to: "/team", label: "Team access", icon: Users }] : []), ...(admin.role !== "manager" ? [{ to: "/activity", label: "Audit log", icon: Activity }] : [])];
  return <div className="app-shell"><aside className={`sidebar ${mobileOpen ? "sidebar-open" : ""}`}><div className="sidebar-brand"><div className="brand-mark"><ShoppingBag size={20}/></div><div><strong>Store Admin</strong><small>CONTROL CENTER</small></div><button className="icon-btn mobile-close" onClick={() => setMobileOpen(false)}><X size={18}/></button></div><div className="workspace"><span className="workspace-dot"/> Main store <ChevronDown size={14}/></div><nav className="side-nav"><span className="nav-caption">WORKSPACE</span>{links.map(link => <NavLink key={link.to} to={link.to} end={link.to === "/"} onClick={() => setMobileOpen(false)} className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`}><link.icon size={18}/>{link.label}{link.to === "/orders" && <span className="nav-pulse"/>}</NavLink>)}</nav><div className="sidebar-bottom"><div className="secure-note"><ShieldCheck size={17}/><div><strong>Protected workspace</strong><span>Role: {admin.role}</span></div></div><button className="profile-button" onClick={logout}><div className="avatar">{admin.full_name.slice(0,1).toUpperCase()}</div><div className="profile-copy"><strong>{admin.full_name}</strong><span>{admin.email}</span></div><LogOut size={17}/></button></div></aside>{mobileOpen && <button className="mobile-backdrop" onClick={() => setMobileOpen(false)} aria-label="Close navigation"/>}<main className="main-area"><header className="topbar"><button className="icon-btn mobile-menu" onClick={() => setMobileOpen(true)}><Menu size={20}/></button><div className="breadcrumbs">Store <span>/</span> <strong>{titleMap[location.pathname] ?? "Admin"}</strong></div><div className="topbar-right"><span className="live-indicator"><i/> {demo ? "Demo data" : "API connected"}</span><div className="avatar avatar-small">{admin.full_name.slice(0,1).toUpperCase()}</div></div></header><div className="page-content">{demo && <div className="demo-banner"><strong>ДЕМО-РЕЖИМ</strong><span>Вымышленные данные. Изменения отключены и не сохраняются.</span><button className="btn btn-small btn-outline" onClick={logout}>Выйти из демо</button></div>}<Routes><Route path="/" element={<Dashboard/>}/><Route path="/products" element={<Products admin={admin}/>}/><Route path="/categories" element={<Categories admin={admin}/>}/><Route path="/orders" element={<Orders admin={admin} readOnly={demo}/>}/><Route path="/team" element={admin.role === "owner" ? <Team/> : <Navigate to="/"/>}/><Route path="/activity" element={admin.role !== "manager" ? <Audit/> : <Navigate to="/"/>}/><Route path="*" element={<Navigate to="/" replace/>}/></Routes></div></main></div>;
}

function PageHeading({ kicker, title, description, action }: { kicker: string; title: string; description: string; action?: ReactNode }) {
  return <div className="page-heading"><div><p className="eyebrow">{kicker}</p><h1>{title}</h1><p className="muted">{description}</p></div>{action}</div>;
}
function Loading() { return <div className="loading-state"><span className="spinner"/> Loading data…</div>; }
function ErrorState({ error }: { error: Error }) { return <div className="alert alert-wide"><CircleAlert size={17}/>{error.message}</div>; }
function Empty({ title }: { title: string }) { return <div className="empty-state"><Package size={25}/><strong>{title}</strong><span>Nothing to show here yet.</span></div>; }
function Stat({ label, value, note, icon: Icon, tone }: { label: string; value: string; note: string; icon: typeof Package; tone: string }) { return <div className="stat-card"><div className={`stat-icon ${tone}`}><Icon size={19}/></div><span className="stat-label">{label}</span><strong>{value}</strong><small>{note}</small></div>; }

function Dashboard() {
  const products = useQuery({ queryKey: ["products", "dashboard"], queryFn: () => api<ProductPage>("/admin/products?limit=100") });
  const orders = useQuery({ queryKey: ["orders"], queryFn: () => api<Order[]>("/admin/orders?limit=100") });
  const categories = useQuery({ queryKey: ["categories"], queryFn: () => api<Category[]>("/admin/categories") });
  if (products.isLoading || orders.isLoading || categories.isLoading) return <Loading/>;
  if (products.error) return <ErrorState error={products.error as Error}/>;
  if (orders.error) return <ErrorState error={orders.error as Error}/>;
  const allOrders = orders.data ?? []; const paid = allOrders.filter(o => ["paid","processing","shipped"].includes(o.status));
  const revenueByCurrency = allOrders.filter(o => ["paid","processing","shipped","delivered"].includes(o.status)).reduce<Record<string,number>>((totals,o) => ({...totals,[o.currency]:(totals[o.currency]??0)+Number(o.total)}),{});
  const revenueCurrencies = Object.keys(revenueByCurrency);
  const revenueValue = revenueCurrencies.length === 0 ? money(0) : revenueCurrencies.length === 1 ? money(revenueByCurrency[revenueCurrencies[0]],revenueCurrencies[0]) : "Multiple";
  const recent = allOrders.slice(0,6);
  return <><PageHeading kicker="STORE SNAPSHOT" title="Overview" description="A clear view of what's happening in your store." action={<span className="date-chip">{new Date().toLocaleDateString(undefined,{weekday:"short",month:"long",day:"numeric",year:"numeric"})}</span>}/><div className="stats-grid"><Stat label="Total products" value={String(products.data?.total ?? 0)} note="Across your catalog" icon={Package} tone="blue"/><Stat label="Categories" value={String(categories.data?.length ?? 0)} note="Organized collections" icon={Boxes} tone="violet"/><Stat label="Active orders" value={String(paid.length)} note="Paid and in fulfilment" icon={ShoppingBag} tone="green"/><Stat label="Recognized revenue" value={revenueValue} note={revenueCurrencies.length > 1 ? "Multiple currencies; not combined" : "Paid orders only"} icon={ArrowUpRight} tone="amber"/></div><section className="panel"><div className="panel-head"><div><h2>Recent orders</h2><p>Latest activity from your customers</p></div><a className="text-link" href="/orders">View all <ArrowUpRight size={15}/></a></div><OrderTable orders={recent}/></section><div className="dashboard-bottom"><section className="panel insight-panel"><div className="panel-head"><div><h2>Catalog health</h2><p>Inventory at a glance</p></div><Package size={18} className="muted-icon"/></div><div className="health-row"><div><span>In stock</span><strong>{(products.data?.items ?? []).filter(p=>p.stock_quantity>0).length}</strong></div><div className="health-track"><i style={{width:`${products.data?.items.length ? (products.data.items.filter(p=>p.stock_quantity>0).length/products.data.items.length)*100 : 0}%`}}/></div></div><div className="health-row"><div><span>Out of stock</span><strong>{(products.data?.items ?? []).filter(p=>p.stock_quantity===0).length}</strong></div><div className="health-track danger-track"><i style={{width:`${products.data?.items.length ? (products.data.items.filter(p=>p.stock_quantity===0).length/products.data.items.length)*100 : 0}%`}}/></div></div></section><section className="panel quick-panel"><div className="panel-head"><div><h2>Quick actions</h2><p>Common store operations</p></div><Settings2 size={18} className="muted-icon"/></div><NavLink to="/products" className="quick-action"><span className="quick-icon"><Plus size={17}/></span><span><strong>Add a product</strong><small>Expand your catalog</small></span><ArrowUpRight size={16}/></NavLink><NavLink to="/categories" className="quick-action"><span className="quick-icon violet-bg"><Boxes size={17}/></span><span><strong>Manage categories</strong><small>Keep products organized</small></span><ArrowUpRight size={16}/></NavLink></section></div></>;
}

function Badge({ value }: { value: string }) { const cls = ["paid","delivered","active"].includes(value) ? "success" : ["processing","pending"].includes(value) ? "warning" : ["shipped"].includes(value) ? "info" : ["expired","cancelled","failed","inactive"].includes(value) ? "danger" : "neutral"; return <span className={`status-badge ${cls}`}>{value.replaceAll("_"," ")}</span>; }
function OrderTable({ orders, onAdvance, onReview }: { orders: Order[]; onAdvance?: (o: Order, next: string) => void; onReview?: (o: Order) => void }) {
  const nextStatus: Record<string,string> = { paid:"processing", processing:"shipped", shipped:"delivered" };
  if (!orders.length) return <Empty title="No orders yet"/>;
  return <div className="table-wrap"><table><thead><tr><th>ORDER</th><th>CUSTOMER</th><th>DATE</th><th>STATUS</th><th className="align-right">TOTAL</th>{(onAdvance || onReview) && <th/>}</tr></thead><tbody>{orders.map(o=><tr key={o.id}><td><strong className="order-id">{o.order_number}</strong></td><td><strong>{o.shipping_name || o.customer_username || "Telegram customer"}</strong><small className="cell-sub">{o.shipping_phone || `ID ${o.customer_telegram_user_id}`}</small></td><td>{dateTime(o.created_at)}</td><td><Badge value={o.status}/></td><td className="align-right amount">{money(o.total,o.currency)}</td>{(onAdvance || onReview) && <td>{o.status === "payment_review" && onReview ? <button className="btn btn-small btn-soft" onClick={()=>onReview(o)}>Review payment</button> : onAdvance && nextStatus[o.status] ? <button className="btn btn-small btn-soft" onClick={()=>onAdvance(o,nextStatus[o.status])}>Mark {nextStatus[o.status]}</button> : null}</td>}</tr>)}</tbody></table></div>;
}

function Products({ admin }: { admin: Admin }) {
  const [search,setSearch] = useState(""); const [offset,setOffset] = useState(0); const [editing,setEditing] = useState<Product | null>(null); const [creating,setCreating] = useState(false);
  const qc = useQueryClient(); const canEdit = admin.role !== "manager";
  const query = useQuery({queryKey:["products",search,offset],queryFn:()=>api<ProductPage>(`/admin/products?limit=20&offset=${offset}${search ? `&search=${encodeURIComponent(search)}` : ""}`)});
  const save = useMutation({mutationFn:(payload:Record<string,unknown>)=>api<Product>(editing ? `/admin/products/${editing.id}` : "/admin/products",{method:editing?"PATCH":"POST",body:JSON.stringify(payload)}),onSuccess:()=>{qc.invalidateQueries({queryKey:["products"]});setEditing(null);setCreating(false);}});
  const products=query.data?.items ?? [];
  return <><PageHeading kicker="CATALOG" title="Products" description="Manage pricing, stock levels and product details." action={canEdit?<button className="btn btn-primary" onClick={()=>setCreating(true)}><Plus size={17}/> Add product</button>:undefined}/><section className="panel"><div className="toolbar"><div className="search-box"><Search size={17}/><input placeholder="Search products…" value={search} onChange={e=>{setSearch(e.target.value);setOffset(0);}}/></div><span className="result-count">{query.data?.total ?? 0} products</span></div>{query.isLoading?<Loading/>:query.error?<ErrorState error={query.error as Error}/>:!products.length?<Empty title="No products found"/>:<div className="table-wrap"><table><thead><tr><th>PRODUCT</th><th>SKU</th><th>PRICE</th><th>INVENTORY</th><th>VISIBILITY</th>{canEdit&&<th/>}</tr></thead><tbody>{products.map(p=><tr key={p.id}><td><div className="product-cell">{p.image_url?<img src={p.image_url} alt="" onError={e=>{e.currentTarget.style.display="none";}}/>:<div className="product-placeholder"><Package size={17}/></div>}<div><strong>{p.name}</strong><small className="cell-sub">{p.slug}</small></div></div></td><td>{p.sku || "—"}</td><td className="amount">{money(p.price,p.currency)}</td><td><span className={p.stock_quantity===0?"stock-empty":p.stock_quantity<5?"stock-low":"stock-good"}>{p.stock_quantity} units</span></td><td><Badge value={p.is_active===false?"inactive":"active"}/></td>{canEdit&&<td><button className="btn btn-small btn-outline" onClick={()=>setEditing(p)}>Edit</button></td>}</tr>)}</tbody></table></div>}<div className="table-footer"><span>Showing {products.length ? offset+1 : 0}–{offset+products.length} of {query.data?.total ?? 0}</span><div><button className="btn btn-small btn-outline" disabled={offset===0} onClick={()=>setOffset(Math.max(0,offset-20))}>Previous</button><button className="btn btn-small btn-outline" disabled={offset+20 >= (query.data?.total??0)} onClick={()=>setOffset(offset+20)}>Next</button></div></div></section>{(creating||editing)&&<ProductModal product={editing} onClose={()=>{setCreating(false);setEditing(null);}} onSave={payload=>save.mutate(payload)} busy={save.isPending} error={save.error as Error|null}/>}</>;
}

function ProductModal({product,onClose,onSave,busy,error}:{product:Product|null;onClose:()=>void;onSave:(p:Record<string,unknown>)=>void;busy:boolean;error:Error|null}) {
  const cats=useQuery({queryKey:["categories"],queryFn:()=>api<Category[]>("/admin/categories")});
  const [name,setName]=useState(product?.name??"");const [slug,setSlug]=useState(product?.slug??"");const [sku,setSku]=useState(product?.sku??"");const [price,setPrice]=useState(String(product?.price??""));const [stock,setStock]=useState(String(product?.stock_quantity??0));const [currency]=useState(product?.currency??"EUR");const [category,setCategory]=useState(product?.category_id??"");const [description,setDescription]=useState(product?.description??"");const [image,setImage]=useState(product?.image_url??"");const [active,setActive]=useState(product?.is_active??true);
  const makeSlug=(v:string)=>v.toLowerCase().trim().replace(/[^a-z0-9]+/g,"-").replace(/^-|-$/g,"");
  return <Modal title={product?"Edit product":"New product"} onClose={onClose}><form className="form-stack" onSubmit={e=>{e.preventDefault();onSave({name,slug,sku:sku||null,price:price.trim(),stock_quantity:Number(stock),currency,category_id:category||null,description:description||null,image_url:image||null,is_active:active});}}><div className="form-grid"><label>Product name<input required value={name} onChange={e=>{setName(e.target.value);if(!product)setSlug(makeSlug(e.target.value));}}/></label><label>URL slug<input required pattern="[a-z0-9]+(?:-[a-z0-9]+)*" value={slug} onChange={e=>setSlug(e.target.value)}/></label><label>SKU<input value={sku} onChange={e=>setSku(e.target.value)}/></label><label>Category<select value={category} onChange={e=>setCategory(e.target.value)}><option value="">Uncategorized</option>{(cats.data??[]).map(c=><option key={c.id} value={c.id}>{c.name}</option>)}</select></label><label>Price<input type="number" min="0" step="0.01" required value={price} onChange={e=>setPrice(e.target.value)}/></label><label>Currency<select value={currency} disabled><option value={currency}>{currency}</option></select><small className="hint">MVP payments are configured for EUR. New products use EUR.</small></label><label>Stock quantity<input type="number" min="0" required value={stock} onChange={e=>setStock(e.target.value)}/></label><label>Image URL<input type="url" value={image} onChange={e=>setImage(e.target.value)} placeholder="https://…"/></label></div><label>Description<textarea rows={3} value={description} onChange={e=>setDescription(e.target.value)}/></label><label className="check-label"><input type="checkbox" checked={active} onChange={e=>setActive(e.target.checked)}/> Visible in catalog</label>{error&&<ErrorState error={error}/>}<ModalActions onClose={onClose} busy={busy}/></form></Modal>;
}

function Categories({admin}:{admin:Admin}) {
  const qc=useQueryClient();const [name,setName]=useState("");const [slug,setSlug]=useState("");const [description,setDescription]=useState("");const [sort,setSort]=useState("0");const [show,setShow]=useState(false);const [error,setError]=useState("");
  const query=useQuery({queryKey:["categories"],queryFn:()=>api<Category[]>("/admin/categories")});
  const create=useMutation({mutationFn:()=>api<Category>("/admin/categories",{method:"POST",body:JSON.stringify({name,slug,description:description||null,sort_order:Number(sort),is_active:true})}),onSuccess:()=>{qc.invalidateQueries({queryKey:["categories"]});setShow(false);setName("");setSlug("");setDescription("");setError("");},onError:e=>setError((e as Error).message)});
  const canEdit=admin.role!=="manager";
  return <><PageHeading kicker="CATALOG" title="Categories" description="Structure your catalog into clear collections." action={canEdit?<button className="btn btn-primary" onClick={()=>setShow(true)}><Plus size={17}/> Add category</button>:undefined}/><section className="panel">{query.isLoading?<Loading/>:query.error?<ErrorState error={query.error as Error}/>:!query.data?.length?<Empty title="No categories yet"/>:<div className="category-grid">{query.data.map(c=><div className="category-card" key={c.id}><div className="category-symbol"><Boxes size={20}/></div><div><strong>{c.name}</strong><small>{c.slug}</small></div><span className="sort-tag">#{c.sort_order}</span>{c.description&&<p>{c.description}</p>}</div>)}</div>}</section>{show&&<Modal title="Create category" onClose={()=>setShow(false)}><form className="form-stack" onSubmit={e=>{e.preventDefault();create.mutate();}}><label>Category name<input required value={name} onChange={e=>{setName(e.target.value);setSlug(e.target.value.toLowerCase().trim().replace(/[^a-z0-9]+/g,"-").replace(/^-|-$/g,""));}}/></label><label>URL slug<input required pattern="[a-z0-9]+(?:-[a-z0-9]+)*" value={slug} onChange={e=>setSlug(e.target.value)}/></label><label>Description<textarea rows={3} value={description} onChange={e=>setDescription(e.target.value)}/></label><label>Sort order<input type="number" min="0" value={sort} onChange={e=>setSort(e.target.value)}/></label>{error&&<ErrorState error={new Error(error)}/>}<ModalActions onClose={()=>setShow(false)} busy={create.isPending}/></form></Modal>}</>;
}

function Orders({admin,readOnly=false}:{admin:Admin;readOnly?:boolean}) {
  const qc=useQueryClient();const [filter,setFilter]=useState("all");const [reviewing,setReviewing]=useState<Order|null>(null);
  const query=useQuery({queryKey:["orders",filter],queryFn:()=>api<Order[]>(`/admin/orders?limit=100${filter!=="all"?`&status=${filter}`:""}`)});
  const advance=useMutation({mutationFn:({order,next}:{order:Order;next:string})=>api<Order>(`/admin/orders/${order.id}/status`,{method:"PATCH",body:JSON.stringify({status:next})}),onSuccess:()=>qc.invalidateQueries({queryKey:["orders"]})});
  const canReview=admin.role==="owner"||admin.role==="admin";
  return <><PageHeading kicker="FULFILMENT" title="Orders" description="Track customer orders and move them through fulfilment."/><section className="panel"><div className="toolbar"><div className="filter-tabs">{["all","awaiting_payment","payment_review","paid","processing","shipped","delivered"].map(s=><button key={s} className={filter===s?"selected":""} onClick={()=>setFilter(s)}>{s==="all"?"All":s.replaceAll("_"," ")}</button>)}</div><span className="result-count">{query.data?.length??0} orders</span></div>{query.isLoading?<Loading/>:query.error?<ErrorState error={query.error as Error}/>:<OrderTable orders={query.data??[]} onAdvance={readOnly?undefined:(order,next)=>advance.mutate({order,next})} onReview={!readOnly&&canReview?setReviewing:undefined}/ >}{advance.error&&<ErrorState error={advance.error as Error}/>}</section>{reviewing&&<PaymentReviewDialog order={reviewing} onClose={()=>setReviewing(null)} onResolved={()=>{setReviewing(null);qc.invalidateQueries({queryKey:["orders"]});}}/>}</>;
}

function PaymentReviewDialog({ order, onClose, onResolved }: { order: Order; onClose: () => void; onResolved: () => void }) {
  const [action, setAction] = useState<"fulfill" | "refund_confirmed">("fulfill");
  const [externalReference, setExternalReference] = useState("");
  const [note, setNote] = useState("");
  const detail = useQuery({ queryKey: ["payment-review", order.id], queryFn: () => api<PaymentReview>(`/admin/orders/${order.id}/payment-review`) });
  const mutation = useMutation({
    mutationFn: () => api<PaymentReviewResult>(`/admin/orders/${order.id}/payment-review`, {
      method: "POST",
      body: JSON.stringify({ action, external_reference: externalReference.trim(), note: note.trim() }),
    }),
    onSuccess: onResolved,
  });
  const ready = externalReference.trim().length > 0 && note.trim().length >= 5;
  return <Modal title={`Payment review · ${order.order_number}`} onClose={onClose}>
    {detail.isLoading ? <Loading/> : detail.error ? <ErrorState error={detail.error as Error}/> : <div className="form-stack">
      <div className="review-facts">
        <div><span>Order status</span><strong>{detail.data?.order_status ?? order.status}</strong></div>
        <div><span>Payment status</span><strong><Badge value={detail.data?.payment_status ?? "pending"}/></strong></div>
        <div><span>Provider</span><strong>{detail.data?.provider ?? "Not recorded"}</strong></div>
        <div><span>Amount</span><strong>{detail.data ? money(detail.data.amount, detail.data.currency) : money(order.total, order.currency)}</strong></div>
        <div><span>Telegram charge ID</span><strong className="mono">{detail.data?.telegram_payment_charge_id ?? "-"}</strong></div>
        <div><span>Provider payment ID</span><strong className="mono">{detail.data?.provider_payment_id ?? "-"}</strong></div>
      </div>
      <label>Resolution<select value={action} onChange={e => setAction(e.target.value as "fulfill" | "refund_confirmed")}>
        <option value="fulfill">Fulfil order (re-acquire released stock)</option>
        <option value="refund_confirmed">Record refund completed with provider</option>
      </select></label>
      <div className="alert alert-wide"><CircleAlert size={16}/>{action === "fulfill" ? "Fulfilment re-acquires released inventory before marking the order paid." : "This only records a refund you already completed with the payment provider. It does not initiate a refund."}</div>
      <label>External reference<input required maxLength={255} value={externalReference} onChange={e => setExternalReference(e.target.value)} placeholder="Provider refund or case reference"/></label>
      <label>Operator note<textarea required minLength={5} maxLength={2000} rows={3} value={note} onChange={e => setNote(e.target.value)} placeholder="What was checked and why this resolution is safe."/></label>
      {mutation.error && <ErrorState error={mutation.error as Error}/>}
      <div className="modal-actions"><button type="button" className="btn btn-outline" onClick={onClose}>Cancel</button><button type="button" className="btn btn-primary" disabled={mutation.isPending || !ready} onClick={() => mutation.mutate()}>{mutation.isPending ? "Saving..." : action === "fulfill" ? "Confirm fulfilment" : "Record refund"}</button></div>
    </div>}
  </Modal>;
}

function Team() {
  const qc=useQueryClient();
  const [show,setShow]=useState(false);
  const [editing,setEditing]=useState<AdminUser|null>(null);
  const [email,setEmail]=useState("");
  const [name,setName]=useState("");
  const [password,setPassword]=useState("");
  const [role,setRole]=useState("manager");
  const [editRole,setEditRole]=useState<"admin"|"manager">("manager");
  const [editActive,setEditActive]=useState(true);
  const query=useQuery({queryKey:["team"],queryFn:()=>api<AdminUser[]>("/admin/users")});
  const create=useMutation({mutationFn:()=>api<AdminUser>("/admin/users",{method:"POST",body:JSON.stringify({email,full_name:name,password,role})}),onSuccess:()=>{qc.invalidateQueries({queryKey:["team"]});setShow(false);setEmail("");setName("");setPassword("");}});
  const update=useMutation({mutationFn:()=>api<AdminUser>(`/admin/users/${editing!.id}`,{method:"PATCH",body:JSON.stringify({role:editRole,is_active:editActive})}),onSuccess:()=>{qc.invalidateQueries({queryKey:["team"]});setEditing(null);}});
  const openEditor=(user:AdminUser)=>{setEditing(user);setEditRole(user.role as "admin"|"manager");setEditActive(user.is_active);update.reset();};
  return <>
    <PageHeading kicker="ACCESS CONTROL" title="Team access" description="Invite administrators and assign the right level of access." action={<button className="btn btn-primary" onClick={()=>setShow(true)}><Plus size={17}/> Add teammate</button>}/>
    <section className="panel">
      {query.isLoading?<Loading/>:query.error?<ErrorState error={query.error as Error}/>:<div className="table-wrap"><table><thead><tr><th>ADMINISTRATOR</th><th>ROLE</th><th>STATUS</th><th>CREATED</th><th/></tr></thead><tbody>{(query.data??[]).map(u=><tr key={u.id}><td><div className="person-cell"><div className="avatar">{u.full_name.slice(0,1).toUpperCase()}</div><div><strong>{u.full_name}</strong><small className="cell-sub">{u.email}</small></div></div></td><td><span className="role-tag">{u.role}</span></td><td><Badge value={u.is_active?"active":"inactive"}/></td><td>{dateTime(u.created_at)}</td><td>{u.role!=="owner"&&<button className="btn btn-small btn-outline" onClick={()=>openEditor(u)}>Manage access</button>}</td></tr>)}</tbody></table></div>}
    </section>
    {show&&<Modal title="Add teammate" onClose={()=>setShow(false)}><form className="form-stack" onSubmit={e=>{e.preventDefault();create.mutate();}}><label>Full name<input required value={name} onChange={e=>setName(e.target.value)}/></label><label>Email<input type="email" required value={email} onChange={e=>setEmail(e.target.value)}/></label><label>Temporary password<input type="password" minLength={12} required value={password} onChange={e=>setPassword(e.target.value)}/><small className="hint">At least 12 characters. Share it securely.</small></label><label>Role<select value={role} onChange={e=>setRole(e.target.value)}><option value="manager">Manager</option><option value="admin">Admin</option></select></label>{create.error&&<ErrorState error={create.error as Error}/>}<ModalActions onClose={()=>setShow(false)} busy={create.isPending}/></form></Modal>}
    {editing&&<Modal title={`Manage access · ${editing.full_name}`} onClose={()=>setEditing(null)}><form className="form-stack" onSubmit={e=>{e.preventDefault();update.mutate();}}><label>Role<select value={editRole} onChange={e=>setEditRole(e.target.value as "admin"|"manager")}><option value="manager">Manager</option><option value="admin">Admin</option></select></label><label className="check-label"><input type="checkbox" checked={editActive} onChange={e=>setEditActive(e.target.checked)}/> Account active</label><p className="hint">Deactivation blocks API access immediately, including requests using an existing access token.</p>{update.error&&<ErrorState error={update.error as Error}/>}<ModalActions onClose={()=>setEditing(null)} busy={update.isPending}/></form></Modal>}
  </>;
}

function Audit() {
  const query=useQuery({queryKey:["audit"],queryFn:()=>api<AuditLog[]>("/admin/audit-logs?limit=100")});
  return <><PageHeading kicker="SECURITY & TRACEABILITY" title="Audit log" description="A record of administrative changes across your store."/><section className="panel">{query.isLoading?<Loading/>:query.error?<ErrorState error={query.error as Error}/>:!query.data?.length?<Empty title="No activity recorded"/>:<div className="activity-list">{query.data.map(item=><div className="activity-item" key={item.id}><div className="activity-icon"><ClipboardList size={17}/></div><div className="activity-main"><strong>{item.action.replaceAll("."," · ").replaceAll("_"," ")}</strong><span>{item.entity_type}{item.entity_id? ` / ${item.entity_id.slice(0,8)}`:""}</span><small>{JSON.stringify(item.details)}</small></div><time>{dateTime(item.created_at)}</time></div>)}</div>}</section></>;
}

function Modal({title,onClose,children}:{title:string;onClose:()=>void;children:ReactNode}) { return <div className="modal-backdrop" onMouseDown={e=>{if(e.target===e.currentTarget)onClose();}}><section className="modal"><div className="modal-head"><h2>{title}</h2><button className="icon-btn" onClick={onClose}><X size={19}/></button></div>{children}</section></div>; }
function ModalActions({onClose,busy}:{onClose:()=>void;busy:boolean}) { return <div className="modal-actions"><button type="button" className="btn btn-outline" onClick={onClose}>Cancel</button><button className="btn btn-primary" disabled={busy}>{busy?"Saving…":"Save changes"}</button></div>; }

export default function App() {
  const {session,login,logout}=useSession();const navigate=useNavigate();
  const location=useLocation();
  const demo = session?.token === "DEMO";
  const me=useQuery({queryKey:["me"],queryFn:()=>api<Admin>("/admin/auth/me"),enabled:!!session&&!demo, retry:false});
  useEffect(()=>{if(me.data&&session&&me.data.id!==session.admin.id){try{sessionStorage.setItem("admin_session",JSON.stringify({...session,admin:me.data}));}catch{logout();}}},[me.data,session,logout,navigate]);
  const handleLogin = (s: Session): boolean => {
    if (!login(s)) return false;
    navigate("/");
    return true;
  };
  const startDemo = () => {
    const admin: Admin = {id:"demo-owner",email:"demo@example.invalid",full_name:"Демо-пользователь",role:"manager",is_active:true,created_at:"2026-12-17T09:00:00Z"};
    if (login({admin,token:"DEMO"})) navigate("/");
  };
  if(!session) return location.pathname==="/login"?<Login onLogin={handleLogin} onDemo={startDemo}/>:<Navigate to="/login" replace/>;
  if(demo) return <Shell admin={session.admin} logout={logout} demo/>;
  if(me.isLoading)return <div className="boot-screen"><span className="spinner"/> Checking access…</div>;
  if(me.error)return <Login onLogin={handleLogin} onDemo={startDemo}/>;
  return <Shell admin={me.data??session.admin} logout={logout}/>;
}

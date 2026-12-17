export type Admin = { id: string; email: string; full_name: string; role: "owner" | "admin" | "manager"; is_active: boolean; created_at: string };
export type Category = { id: string; name: string; slug: string; description: string | null; sort_order: number; is_active?: boolean };
export type Product = { id: string; category_id: string | null; name: string; slug: string; description: string | null; sku: string | null; price: string | number; currency: string; stock_quantity: number; image_url: string | null; is_active?: boolean };
export type ProductPage = { items: Product[]; total: number; limit: number; offset: number };
export type Order = { id: string; order_number: string; status: string; currency: string; subtotal: string | number; total: string | number; shipping_name: string | null; shipping_phone: string | null; shipping_address: string | null; created_at: string; customer_telegram_user_id: number; customer_username: string | null };
export type AuditLog = { id: string; admin_user_id: string | null; action: string; entity_type: string; entity_id: string | null; details: Record<string, unknown>; created_at: string };
export type AdminUser = Admin;

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? "";

const demoProducts: Product[] = [
  {id:"demo-product-1",category_id:"demo-category-1",name:"Керамическая чашка",slug:"ceramic-cup",description:"Матовая керамика ручной работы.",sku:"CER-001",price:"18.90",currency:"EUR",stock_quantity:24,image_url:null,is_active:true},
  {id:"demo-product-2",category_id:"demo-category-2",name:"Настольная лампа",slug:"desk-lamp",description:"Минималистичная лампа для рабочего стола.",sku:"LMP-002",price:"64.00",currency:"EUR",stock_quantity:7,image_url:null,is_active:true},
  {id:"demo-product-3",category_id:"demo-category-1",name:"Льняной шоппер",slug:"linen-shopper",description:"Плотный натуральный лён.",sku:"BAG-003",price:"22.50",currency:"EUR",stock_quantity:0,image_url:null,is_active:false},
  {id:"demo-product-4",category_id:"demo-category-2",name:"Настольный органайзер",slug:"desk-organizer",description:"Организация рабочего пространства.",sku:"ORG-004",price:"29.90",currency:"EUR",stock_quantity:13,image_url:null,is_active:true}
];
const demoCategories: Category[] = [
  {id:"demo-category-1",name:"Аксессуары",slug:"accessories",description:"Повседневные вещи и аксессуары.",sort_order:1,is_active:true},
  {id:"demo-category-2",name:"Для дома",slug:"home",description:"Предметы для дома и рабочего места.",sort_order:2,is_active:true}
];
const demoOrders: Order[] = [
  {id:"demo-order-1",order_number:"TS-DEMO-1042",status:"processing",currency:"EUR",subtotal:"82.90",total:"82.90",shipping_name:"Анна Смирнова",shipping_phone:"+371 200 000 01",shipping_address:"Riga",created_at:"2026-12-17T08:30:00Z",customer_telegram_user_id:100000001,customer_username:"anna_demo"},
  {id:"demo-order-2",order_number:"TS-DEMO-1041",status:"paid",currency:"EUR",subtotal:"41.40",total:"41.40",shipping_name:"Иван Петров",shipping_phone:"+371 200 000 02",shipping_address:"Riga",created_at:"2026-12-16T15:10:00Z",customer_telegram_user_id:100000002,customer_username:"ivan_demo"},
  {id:"demo-order-3",order_number:"TS-DEMO-1040",status:"shipped",currency:"EUR",subtotal:"64.00",total:"64.00",shipping_name:"Мария Озола",shipping_phone:"+371 200 000 03",shipping_address:"Jurmala",created_at:"2026-12-15T11:20:00Z",customer_telegram_user_id:100000003,customer_username:"maria_demo"},
  {id:"demo-order-4",order_number:"TS-DEMO-1039",status:"awaiting_payment",currency:"EUR",subtotal:"18.90",total:"18.90",shipping_name:"Демо-клиент",shipping_phone:"+371 200 000 04",shipping_address:"Riga",created_at:"2026-12-14T09:45:00Z",customer_telegram_user_id:100000004,customer_username:"customer_demo"}
];

function readAccessToken(): string | null {
  try {
    return sessionStorage.getItem("admin_access_token");
  } catch {
    return null;
  }
}

function clearAccessToken(): void {
  try {
    sessionStorage.removeItem("admin_access_token");
  } catch {
    // The unauthorized event must still be dispatched if browser storage is blocked.
  }
}

function formatApiError(data: unknown, status: number): string {
  if (data && typeof data === "object" && "detail" in data) {
    const detail = (data as { detail?: unknown }).detail;
    if (typeof detail === "string" && detail.trim()) return detail;
    if (Array.isArray(detail)) {
      const messages = detail.map((item) => {
        if (!item || typeof item !== "object") return null;
        const entry = item as { loc?: unknown; msg?: unknown };
        const message = typeof entry.msg === "string" ? entry.msg : "";
        const location = Array.isArray(entry.loc)
          ? entry.loc.filter((part): part is string | number => typeof part === "string" || typeof part === "number").join(".")
          : "";
        return message ? (location ? `${location}: ${message}` : message) : null;
      }).filter((message): message is string => message !== null);
      if (messages.length) return messages.join("; ");
    }
  }
  return `Request failed (${status})`;
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const isLoginRequest = path === "/admin/auth/login";
  const token = isLoginRequest ? null : readAccessToken();
  if (token === "DEMO") {
    if ((init.method ?? "GET").toUpperCase() !== "GET") throw new Error("В демо-режиме изменения отключены.");
    const pathname = path.split("?")[0];
    if (pathname === "/admin/products") {
      const search = new URLSearchParams(path.split("?")[1] ?? "").get("search")?.toLowerCase() ?? "";
      const items = demoProducts.filter(item => !search || item.name.toLowerCase().includes(search) || item.sku?.toLowerCase().includes(search));
      return {items,total:items.length,limit:20,offset:0} as T;
    }
    if (pathname === "/admin/categories") return demoCategories as T;
    if (pathname === "/admin/orders") {
      const status = new URLSearchParams(path.split("?")[1] ?? "").get("status");
      return (status ? demoOrders.filter(order=>order.status===status) : demoOrders) as T;
    }
    return [] as T;
  }
  const headers = new Headers(init.headers);
  if (init.body && !(init.body instanceof FormData)) headers.set("Content-Type", "application/json");
  if (token) headers.set("Authorization", `Bearer ${token}`);
  let response: Response;
  try {
    response = await fetch(`${API_BASE}/api/v1${path}`, { ...init, headers });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new Error("Unable to reach the API. Check the connection and API URL.");
  }
  if (response.status === 204) return undefined as T;
  const responseText = await response.text();
  let data: unknown = null;
  if (responseText) {
    try {
      data = JSON.parse(responseText) as unknown;
    } catch {
      // Non-JSON responses are handled with a safe status-based message below.
    }
  }
  if (!response.ok) {
    if (response.status === 401 && !isLoginRequest) {
      clearAccessToken();
      window.dispatchEvent(new Event("admin:unauthorized"));
    }
    throw new Error(formatApiError(data, response.status));
  }
  return data as T;
}

export const money = (value: string | number, currency = "EUR") =>
  new Intl.NumberFormat(undefined, { style: "currency", currency }).format(Number(value));
export const dateTime = (value: string) => new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(new Date(value));
export type PaymentReview = { order_id: string; order_number: string; order_status: string; payment_id: string; payment_status: string; provider: string; amount: string | number; currency: string; provider_payment_id: string | null; telegram_payment_charge_id: string | null };
export type PaymentReviewResult = { order_id: string; order_number: string; order_status: string; payment_id: string; payment_status: string; resolution: string };

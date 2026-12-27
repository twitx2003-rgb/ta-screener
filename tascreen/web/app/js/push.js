// This phone's notifications: asked for only by a press of the button.
import {post} from "./api.js";

const standalone = () => matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
const apple = () => /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const bytes = (text) => Uint8Array.from(atob(text.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));

async function current() {
  if (!("serviceWorker" in navigator)) return null;
  const registration = await navigator.serviceWorker.getRegistration();
  return registration && registration.pushManager ? registration.pushManager.getSubscription() : null;
}

export const device = {
  async state() {
    if (apple() && !standalone()) return "install";
    if (!("serviceWorker" in navigator && "PushManager" in window && "Notification" in window)) return "unsupported";
    if (Notification.permission === "denied") return "denied";
    return Notification.permission === "granted" && await current() ? "on" : "off";
  },
  async turnOn(key) {
    if (await Notification.requestPermission() !== "granted") throw new Error("בלי אישור אי אפשר לשלוח התראות. אפשר לאשר בהגדרות הטלפון.");
    const registration = await navigator.serviceWorker.ready, old = await registration.pushManager.getSubscription();
    if (old) await old.unsubscribe();                     // it may belong to an older key
    const subscription = await registration.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: bytes(key)});
    try { await post("subscribe", {subscription: subscription.toJSON()}); } catch (error) { await subscription.unsubscribe(); throw error; }
  },
  async turnOff() {
    const subscription = await current();
    if (!subscription) return;
    await post("unsubscribe", {endpoint: subscription.endpoint});
    await subscription.unsubscribe();
  },
  async test() { await post("test", {endpoint: (await current()).endpoint}); },
  // phones change a subscription by themselves: tell the server which one this phone has now
  async keep() {
    if (await this.state() !== "on") return;
    const subscription = await current(), last = localStorage.getItem("push"), now = subscription.endpoint;
    if (last === now) return;
    await post("subscribe", {subscription: subscription.toJSON()});
    localStorage.setItem("push", now);
  },
};

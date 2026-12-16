self.addEventListener("push", event => {
  let payload = {};
  try { payload = event.data ? event.data.json() : {}; } catch { payload = { title: "NEXUS · Novo sinal", body: event.data?.text?.() ?? "Um sinal estratégico foi confirmado." }; }
  const title = payload.title || "NEXUS · Novo sinal";
  const options = {
    body: payload.body || "Um sinal estratégico foi confirmado.",
    tag: payload.id || "nexus-signal-alert",
    renotify: false,
    data: { url: payload.url || "/signals" },
  };
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener("notificationclick", event => {
  event.notification.close();
  const target = new URL(event.notification.data?.url || "/signals", self.location.origin).href;
  event.waitUntil((async () => {
    const clients = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const client of clients) {
      if (client.url.startsWith(self.location.origin) && "focus" in client) {
        await client.focus();
        if ("navigate" in client) await client.navigate(target);
        return;
      }
    }
    await self.clients.openWindow(target);
  })());
});

// Avisos al celular de las líderes: llegan aunque la página esté cerrada.
self.addEventListener("push", function (e) {
  var d = {};
  try { d = e.data ? e.data.json() : {}; } catch (err) { d = {texto: e.data ? e.data.text() : ""}; }
  e.waitUntil(self.registration.showNotification(d.titulo || "Supernovas", {
    body: d.texto || "Te respondimos tu consulta.",
    icon: d.logo === false ? undefined : "/img/logo-sn-192.png",
    badge: d.logo === false ? undefined : "/img/logo-sn-64.png",
    tag: "respuestas",          // un aviso nuevo reemplaza al anterior en vez de apilarse
    renotify: true,
    data: {url: d.url || "/consultas"}
  }));
});
self.addEventListener("notificationclick", function (e) {
  e.notification.close();
  var url = (e.notification.data && e.notification.data.url) || "/consultas";
  e.waitUntil(clients.matchAll({type: "window", includeUncontrolled: true}).then(function (lista) {
    for (var i = 0; i < lista.length; i++) {
      if (lista[i].url.indexOf("/consultas") >= 0 && "focus" in lista[i]) { lista[i].navigate(url); return lista[i].focus(); }
    }
    return clients.openWindow(url);
  }));
});

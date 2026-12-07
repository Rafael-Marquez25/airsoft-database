const viewer = document.querySelector("#photo-viewer");

if (typeof viewer?.showModal === "function") {
  const image = viewer.querySelector("img");
  const status = viewer.querySelector('[role="status"]');
  const closeButton = viewer.querySelector("button");
  let opener;
  let latestLoad = 0;

  async function openPhoto(event) {
    if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) {
      return;
    }

    event.preventDefault();
    const link = event.currentTarget;
    const load = ++latestLoad;
    opener = link;
    image.alt = link.dataset.photoAlt;
    image.hidden = true;
    status.textContent = "Cargando foto…";
    status.hidden = false;
    viewer.showModal();
    document.body.classList.add("photo-viewer-open");
    image.src = link.href;

    try {
      await image.decode();
    } catch {
      if (viewer.open && load === latestLoad) {
        status.textContent = "No se pudo cargar la foto. Cierra el visor y vuelve a abrirla.";
      }
      return;
    }

    if (viewer.open && load === latestLoad) {
      image.hidden = false;
      status.hidden = true;
    }
  }

  for (const link of document.querySelectorAll(".gallery-photo")) {
    link.setAttribute("aria-haspopup", "dialog");
    link.addEventListener("click", openPhoto);
  }

  closeButton.addEventListener("click", () => viewer.close());
  viewer.addEventListener("click", (event) => {
    if (event.target === viewer) {
      viewer.close();
    }
  });
  viewer.addEventListener("close", () => {
    if (!viewer.open) {
      document.body.classList.remove("photo-viewer-open");
      image.removeAttribute("src");
      opener?.focus({ preventScroll: true });
    }
  });
}

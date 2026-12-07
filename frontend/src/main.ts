import { createElement } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";

const appRoot = document.querySelector<HTMLDivElement>("#app");

if (!appRoot) {
  throw new Error("App root element #app was not found");
}

createRoot(appRoot).render(createElement(App));

import { createRoot } from "react-dom/client";
import MainView from "./MainView";
import CountdownView from "./CountdownView";
import RegionSelectorView from "./RegionSelectorView";
import "./style.css";
const view = new URLSearchParams(location.search).get("view");
createRoot(document.getElementById("root")!).render(
  view === "region-selector" ? (
    <RegionSelectorView />
  ) : view === "countdown" ? (
    <CountdownView />
  ) : (
    <MainView />
  ),
);

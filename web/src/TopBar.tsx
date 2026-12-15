import type { ReactNode } from "react";
import { IconChevron } from "./Icons";

export type TopBarScreen = "home" | "project" | "create" | "channels" | "settings" | "health";

const SCREEN_LABEL: Record<TopBarScreen, string> = {
  home: "Your videos",
  project: "Studio",
  create: "New video",
  channels: "Channels",
  settings: "Settings",
  health: "App health",
};

/**
 * The 48px top bar (SPEC §4.1): breadcrumb left, status pill right.
 *
 * The mockups also show an active-channel chip here. App.tsx does not hold
 * the channel list (Channels.tsx fetches it itself), and SPEC §4.1 says to
 * leave the chip out rather than add new API calls for it — so it is
 * deliberately absent until the app state carries it.
 */
export default function TopBar({ screen, children }: { screen: TopBarScreen; children?: ReactNode }) {
  return (
    <header className="topbar">
      <div className="crumb" aria-label={`AVG Studio, ${SCREEN_LABEL[screen]}`}>
        <span>AVG Studio</span>
        <IconChevron />
        <b aria-current="page">{SCREEN_LABEL[screen]}</b>
      </div>
      <div className="topbar__r">{children}</div>
    </header>
  );
}

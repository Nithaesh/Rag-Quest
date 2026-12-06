import { BrowserRouter, Route, Routes } from "react-router";
import { AskScreen } from "./chat/AskScreen";
import { InvestigationScreen } from "./investigation/InvestigationScreen";
import { ReportScreen } from "./report/ReportScreen";
import { BottomNav } from "./shared/BottomNav";
import { Header } from "./shared/Header";
import { SourcesScreen } from "./sources/SourcesScreen";

export function App() {
  return (
    <BrowserRouter>
      <div className="dynamic-backdrop" aria-hidden="true">
        <div className="dynamic-backdrop__orb dynamic-backdrop__orb--1" />
        <div className="dynamic-backdrop__orb dynamic-backdrop__orb--2" />
        <div className="dynamic-backdrop__orb dynamic-backdrop__orb--3" />
      </div>
      <div className="relative z-10 min-h-screen flex flex-col">
        <Header />
        <Routes>
          <Route path="/" element={<AskScreen />} />
          <Route path="/investigate" element={<InvestigationScreen />} />
          <Route path="/sources" element={<SourcesScreen />} />
          <Route path="/report" element={<ReportScreen />} />
        </Routes>
        <BottomNav />
      </div>
    </BrowserRouter>
  );
}

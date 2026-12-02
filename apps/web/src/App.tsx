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
      <div className="min-h-screen flex flex-col">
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

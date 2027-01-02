import React from 'react';
import { BrowserRouter, Routes, Route } from 'react-router-dom';
import LandingPage from './pages/LandingPage';
import SignupPage from './pages/SignupPage';
import BillingPortalPage from './pages/BillingPortalPage';
import SetupGuidePage from './pages/SetupGuidePage';
import PlatformConsolePage from './pages/PlatformConsolePage';

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<LandingPage />} />
        <Route path="/download" element={<LandingPage />} />
        <Route path="/signup" element={<SignupPage />} />
        <Route path="/billing" element={<BillingPortalPage />} />
        <Route path="/setup-guide" element={<SetupGuidePage />} />
        <Route path="/:secretSlug" element={<PlatformConsolePage />} />
      </Routes>
    </BrowserRouter>
  );
}

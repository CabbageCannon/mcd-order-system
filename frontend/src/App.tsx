import { Navigate, Route, Routes } from 'react-router-dom'
import { AdminPage } from './pages/AdminPage'
import { CustomerOrderPage } from './pages/CustomerOrderPage'

export function App() {
  return <Routes>
    <Route path="/order/:token" element={<CustomerOrderPage />} />
    <Route path="/admin" element={<Navigate to="/admin/agent" replace />} />
    <Route path="/admin/agent" element={<AdminPage />} />
    <Route path="*" element={<Navigate to="/admin/agent" replace />} />
  </Routes>
}

import { StrictMode } from 'react';
import ReactDOM from 'react-dom/client';
import './index.css';
import App from './App.jsx';
import ErrorBoundary from './components/ErrorBoundary.jsx';
import { AuthProvider } from './contexts/AuthContext.jsx';
import { installErrorReporting } from './lib/errorReporting';
import { startStayTimer } from './lib/stayTimer';

// Production builds report uncaught browser errors to the server.
installErrorReporting();
// Production visits show their length in the web server's access log.
if (import.meta.env.PROD) startStayTimer();

const root = ReactDOM.createRoot(document.getElementById('root'));
root.render(
  <StrictMode>
    <ErrorBoundary>
      <AuthProvider>
        <App />
      </AuthProvider>
    </ErrorBoundary>
  </StrictMode>
);

import React from 'react';
import { createRoot } from 'react-dom/client';
import App from './App.jsx';
import './styles/huigou-mobile.css';

const rootEl = document.getElementById('root');
createRoot(rootEl).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);

import '@chatscope/chat-ui-kit-styles/dist/default/styles.min.css';
import './App.css';

import { useState, useEffect } from 'react';
import multiavatar from '@multiavatar/multiavatar';
import Login from './Login';
import Signup from './Signup';
import Chatroom from './chatroom/Chatroom';

export default function App() {
  const [currentUser, setCurrentUser] = useState(null); 
  const [authScreen, setAuthScreen] = useState("login");
  const [checkingSession, setCheckingSession] = useState(true);

  // On page load, ask the backend if the session cookie is still valid
  useEffect(() => {
    fetch("http://localhost:5000/me", { credentials: "include" })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (data) {
          const svg = multiavatar(data.userName);
          setCurrentUser({
            name: data.userName,
            avatar: `data:image/svg+xml;utf8,${encodeURIComponent(svg)}`
          });
        }
      })
      .catch(() => {})
      .finally(() => setCheckingSession(false));
  }, []);

  const handleSignOut = () => {
    fetch("http://localhost:5000/Logout", { method: "POST", credentials: "include" });
    setCurrentUser(null);
    setAuthScreen("login");
  };

  // Wait for the session check so the login page doesn't flash on refresh
  if (checkingSession) return null;

  // ==========================================================================
  // 1. GATEWAY ROUTING FOR UNAUTHENTICATED USERS
  // ==========================================================================
  if (!currentUser) {
    if (authScreen === "signup") {
      return (
        <Signup 
          onSignup={(userData) => setCurrentUser(userData)} 
          onSwitchToLogin={() => setAuthScreen("login")} 
        />
      );
    }
    return (
      <Login 
        onLogin={(userData) => setCurrentUser(userData)} 
        onSwitchToSignup={() => setAuthScreen("signup")} 
      />
    );
  }

  // ==========================================================================
  // 2. CORE INTEGRATED APPLICATION VIEW
  // ==========================================================================
  return (
    <Chatroom 
      currentUser={currentUser} 
      onSignOut={handleSignOut} 
    />
  );
}
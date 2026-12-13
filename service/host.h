#pragma once

#include <string>

// The service invokes these callbacks serially on its main thread.
// Keep them bounded so the service can process stop and shutdown controls.
std::string processRequest(const std::string& message, const std::wstring& ownerSid);
void onDisconnect();
void onTick();
void onShutdown();

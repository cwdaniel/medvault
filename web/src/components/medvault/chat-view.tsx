"use client"

// "Ask the AI": the Assistant at full size (assistant-chat.tsx). When one of its tools opens a
// scan, the store switches to that study with the same conversation in the side panel.

import { AssistantChat } from "./assistant-chat"

export function ChatView() {
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="min-h-0 flex-1"><AssistantChat /></div>
      <div className="border-t px-4 py-2 text-[11.5px] text-muted-foreground lg:px-6">
        AI answers can be wrong or out of date. Use them to understand things and prepare questions — your doctor is the reference. For anything urgent, call your doctor or emergency services.
      </div>
    </div>
  )
}

import { useMemo } from "react";
import {
  type ReceivedChatMessage,
  type TextStreamData,
  useChat,
  useRoomContext,
  useTranscriptions,
} from "@livekit/components-react";

export default function useChatAndTranscription() {
  const transcriptions: TextStreamData[] = useTranscriptions();
  const chat = useChat();
  const room = useRoomContext();

  const mergedTranscriptions = useMemo(() => {
    const localParticipant = room?.localParticipant;
    const localIdentity = localParticipant?.identity;
    
    const merged: Array<ReceivedChatMessage> = [
      ...transcriptions.map((transcription): ReceivedChatMessage => {
        const senderIdentity = transcription.participantInfo.identity;
        const isLocal = senderIdentity === localIdentity;
        const sender = isLocal
          ? localParticipant
          : Array.from(room?.remoteParticipants.values() ?? []).find(
              (p) => p.identity === senderIdentity,
            );

        return {
          id: transcription.streamInfo.id,
          timestamp: transcription.streamInfo.timestamp,
          message: transcription.text,
          from: sender,
        };
      }),
      ...chat.chatMessages,
    ];
    return merged.sort((a, b) => a.timestamp - b.timestamp);
  }, [transcriptions, chat.chatMessages, room]);

  return { messages: mergedTranscriptions, send: chat.send };
}

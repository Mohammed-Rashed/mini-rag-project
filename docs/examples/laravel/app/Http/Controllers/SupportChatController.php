<?php

namespace App\Http\Controllers;

use App\Services\SanadClient;
use App\Services\SanadException;
use Illuminate\Http\Request;
use Illuminate\Support\Str;

final class SupportChatController extends Controller
{
    public function show(Request $request)
    {
        return view('support', [
            'turns' => $request->session()->get('sanad.turns', []),
            'requestId' => (string) Str::uuid(), // one idempotency key per message form
        ]);
    }

    public function send(Request $request, SanadClient $sanad)
    {
        $data = $request->validate([
            'message' => ['required', 'string', 'max:1000'],
            'request_id' => ['required', 'uuid'],
        ]);
        // Identity comes from your own auth; never from the request body.
        $userId = 'user-'.$request->user()->getAuthIdentifier();
        // Demo storage: the session. In production keep it in your DB, per user.
        $conversationId = $request->session()->get('sanad.conversation_id');

        try {
            $reply = $sanad->chat($data['message'], $conversationId, $userId, $data['request_id']);
        } catch (SanadException $error) {
            $text = match ($error->errorCode) {
                'quota_exceeded', 'rate_limited' => 'The assistant is busy. Please try again shortly.',
                default => 'The assistant is unavailable right now. Please try again.',
            };
            return back()->withInput()->with('sanad_error', $text);
        }

        $request->session()->put('sanad.conversation_id', $reply['conversation_id']);
        $request->session()->push('sanad.turns', ['question' => $data['message'], 'reply' => $reply]);
        return redirect()->route('support.show');
    }
}

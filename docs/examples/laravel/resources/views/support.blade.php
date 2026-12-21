<!doctype html>
<html lang="{{ app()->getLocale() }}">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Support</title></head>
<body>
  <h1>Support</h1>
  @foreach ($turns as $turn)
    <p><strong>You:</strong> {{ $turn['question'] }}</p>
    <p dir="auto"><strong>Assistant:</strong> {{ $turn['reply']['answer'] }}</p>
    @foreach ($turn['reply']['sources'] as $source)
      <small>{{ $source['document_name'] }}@if ($source['page']) · page {{ $source['page'] }}@endif</small><br>
    @endforeach
  @endforeach
  @if (session('sanad_error')) <p role="alert">{{ session('sanad_error') }}</p> @endif
  <form method="post" action="{{ route('support.send') }}">
    @csrf
    <input type="hidden" name="request_id" value="{{ old('request_id', $requestId) }}">
    <textarea name="message" maxlength="1000" required>{{ old('message') }}</textarea>
    <button>Send</button>
  </form>
</body>
</html>

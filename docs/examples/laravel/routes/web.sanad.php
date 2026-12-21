use App\Http\Controllers\SupportChatController;

Route::middleware('auth')->group(function () {
    Route::get('/support', [SupportChatController::class, 'show'])->name('support.show');
    Route::post('/support', [SupportChatController::class, 'send'])->name('support.send');
});

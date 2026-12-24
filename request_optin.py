def _text_stream_opt_in(agent, turn_id, original_user_message, api_kwargs):
    """Only release tool-free speech if every held transform explicitly permits this turn."""
    held = getattr(agent, "_held_transforms", ())
    if (not held or getattr(agent, "platform", "") != "api_server"
            or not isinstance(original_user_message, str)):
        return
    # Voice policy is installed only for the private terminal profile. Each
    # request is evaluated again after tools and before the next model call.
    for cb in held:
        prepare = getattr(cb, "prepare_voice_request", None)
        if prepare:
            prepare(turn_id, original_user_message, api_kwargs)
    if not getattr(agent, "stream_delta_callback", None):
        return
    try:
        if len(held) != 2 or not all(getattr(cb, "allow_text_stream", None) and
                cb.allow_text_stream(turn_id, original_user_message) is True for cb in held):
            return
    except Exception:
        return
    for field in ("tools", "tool_choice", "parallel_tool_calls", "functions", "function_call"):
        api_kwargs.pop(field, None)
    agent._hold_stream = False

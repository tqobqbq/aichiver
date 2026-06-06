def render_url(url, *, db=None, stage='production'):
    if stage == 'production':
        return {'html': '<main><dt>title</dt><dt>body</dt></main>', 'record_keys': []}
    body = 'Body text for ' + url
    return {'html': '<main><dt>title</dt><dd>Title</dd><dt>body</dt><dd>' + body + '</dd></main>', 'record_keys': [url]}
def get_record_by_url(url, *, db=None, stage='production'):
    return []

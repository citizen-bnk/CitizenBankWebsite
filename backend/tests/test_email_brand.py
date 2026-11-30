from app.libs.email_brand import brand_outgoing,render_email,button,plain_email,MARKER

def test_email_uses_one_brand_shell_and_preserves_signed_action_url():
    url='https://citizenbank.co.ls/invite-acceptance?token=example&next=%2Fboard'
    old='<html><head><style>body{color:red}</style></head><body><h2>Hello</h2><a href="'+url+'" style="background:red">Accept invitation</a><p>Keep this private.</p></body></html>'
    branded=brand_outgoing('Invitation <example>',old)
    assert branded.count(MARKER)==1
    assert 'body{color:red}' not in branded and 'background:red' not in branded
    assert 'token=example&amp;next=%2Fboard' in branded
    assert 'Keep this private.' in branded
    assert brand_outgoing('Invitation',branded)==branded
    assert url in plain_email(branded)

def test_email_fallback_and_links_do_not_depend_on_images_or_external_css():
    content=render_email('Payment recorded','<p>Example receipt: R1,000.00.</p>'+button('View portfolio','https://citizenbank.co.ls/my-subscriptions'))
    assert 'Citizen Digital Ltd' in content and 'R1,000.00' in plain_email(content)
    assert 'font-family:Arial' in content and 'max-width:600px' in content
    assert '123 Financial Ave' not in content
    assert '<script' not in brand_outgoing('Update','<script>bad()</script><p>Safe</p>')
    assert 'javascript:' not in brand_outgoing('Update','<a href="javascript:bad()">Open</a>')

from app.libs.achievement_policy import visible_audiences,audience_record

def test_achievement_audiences_respect_roles():
    assert visible_audiences(['customer'])=={'public','authenticated'}
    assert 'investors' in visible_audiences(['shareholder'])
    assert 'staff' not in visible_audiences(['shareholder'])
    assert 'board' not in visible_audiences(['investor'])
    assert 'board' in visible_audiences(['board_member'])
    assert visible_audiences(['super_admin'])=={'public','authenticated','investors','board','staff'}

def test_source_notes_and_creator_never_leave_the_admin_record():
    row={'id':1,'title':'Milestone','visibility':'public','source_notes':'Private bank correspondence','created_by':'private-user-id','source_reference':'private-message-id'}
    assert audience_record(row)=={'id':1,'title':'Milestone','visibility':'public'}

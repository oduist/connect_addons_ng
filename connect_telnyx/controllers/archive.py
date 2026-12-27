from odoo.exceptions import AccessError
from odoo.http import Controller, request, route


class ArchiveController(Controller):
    @route('/telnyx/recording/<int:record_id>/audio', methods=['GET'],
           type='http', auth='user')
    def archive_audio(self, record_id):
        try:
            recording = request.env['connect.recording'].search([('id', '=', record_id)], limit=1)
            if not recording:
                return request.not_found()
            state = recording.sudo().telnyx_archive_state
            # An open player can request another range after manual removal.
            if state not in ('stored', 'removing', 'blocked') and not (state == 'removed' and recording.media_url):
                return request.not_found()
            audio = recording._archive_audio()
        except AccessError:
            return request.not_found()
        if not audio:
            # The core route performs a fresh ACL check and resolves the
            # current Telnyx download. No cloud URLs enter the browser.
            return request.redirect('/connect/recording/%d' % record_id)
        data, mime = audio
        response = request.make_response(data, headers=[
            ('Content-Type', mime), ('Cache-Control', 'private, no-store'),
            ('X-Content-Type-Options', 'nosniff')])
        response.make_conditional(request.httprequest.environ, accept_ranges=True,
                                  complete_length=len(data))
        return response

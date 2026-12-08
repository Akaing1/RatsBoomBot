import unittest

from bot.command_blocks import execute, validate_command


class CustomCommandRoutes(unittest.TestCase):
    def test_only_matching_path_runs(self):
        routes = ['wins', 'losses', 'score', 'reset wins', 'reset losses', 'reset all']
        command = dict(name='aram', enabled=True, permission='everyone', cooldown=0,
                       blocks=[dict(type='subcommand', name=path,
                                    blocks=[dict(type='reply', message=path)]) for path in routes])
        for path in routes:
            result = execute(command, user='Rat', channel='mei', args=path.upper())
            self.assertEqual(result['messages'], [path])
        self.assertEqual(execute(command, user='Rat', channel='mei', args='reset')['messages'], [])
        command['blocks'].append(command['blocks'][0])
        with self.assertRaises(ValueError):
            validate_command(command)

    def test_phrase_response_checks_caller(self):
        branch = dict(type='if', condition='user_equals', value='@mEi',
                      then=[dict(type='reply', message='Welcome back!')],
                      **{'else': [dict(type='reply', message='Hi {user.name}!')]})
        command = dict(name='hello', enabled=True, permission='everyone', cooldown=0,
                       trigger=dict(mode='exact', phrase='hi meinya'), blocks=[branch])
        for user, expected in [('Mei', 'Welcome back!'), ('Rat', 'Hi Rat!')]:
            self.assertEqual(execute(command, user=user, channel='mei')['messages'], [expected])
